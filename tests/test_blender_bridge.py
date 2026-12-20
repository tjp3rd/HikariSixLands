"""Offline tests for animepipe.blueprint_3d.blender_bridge.

Everything is synthetic and offline: no Blender binary, no network, no file
writes by the module under test. Generated scripts are checked with ast only.
"""

from __future__ import annotations

import ast
import dataclasses
import json
import math
import socket
import subprocess
import sys
from pathlib import Path

from typing import Any, cast
import pytest

from animepipe.blueprint_3d import blender_bridge as bb


@pytest.fixture(autouse=True)
def _offline(monkeypatch):
    def _blocked(*args, **kwargs):
        raise AssertionError("network or subprocess use attempted during offline test")

    monkeypatch.setattr(socket, "socket", _blocked)
    monkeypatch.setattr(socket, "create_connection", _blocked)
    monkeypatch.setattr(subprocess, "run", _blocked)
    monkeypatch.setattr(subprocess, "Popen", _blocked)


def _spec(**kw) -> bb.BlenderPassSpec:
    base = dict(shot_id="S01", fps=24, total_frames=24, resolution=(640, 360))
    base.update(kw)
    return bb.BlenderPassSpec(**base)


def _embedded_spec(script: str) -> dict:
    tree = ast.parse(script)
    for node in tree.body:
        if isinstance(node, ast.Assign) and getattr(node.targets[0], "id", None) == "SPEC":
            return ast.literal_eval(node.value)
    raise AssertionError("SPEC assignment missing")


# --------------------------------------------------------------------------- #
# Module hygiene
# --------------------------------------------------------------------------- #
def test_module_does_not_import_bpy_and_exports():
    assert "bpy" not in sys.modules
    source = Path(bb.__file__).read_text(encoding="utf-8")
    tree = ast.parse(source)
    imported = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.update(a.name for a in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported.add(node.module)
    assert "bpy" not in imported
    for name in bb.__all__:
        assert hasattr(bb, name)
    assert {"BlenderPassSpec", "generate_blender_script", "build_blender_command", "validate_blender_script"} <= set(
        bb.__all__
    )
    assert bb.BRIDGE_PASSES == ("depth", "normal", "canny", "lineart")


def test_no_banned_terms_in_sources():
    import re

    banned = ["anim" + "pipe", "Shot" + "Manifest", "Sheet" + "Manifest"]
    for path in (Path(bb.__file__), Path(__file__)):
        text = path.read_text(encoding="utf-8")
        lowered = text.lower()
        for term in banned:
            assert term.lower() not in lowered.replace("animepipe", ""), (path.name, term)
        assert re.search(r"\b" + "I" + "GS" + r"\b", text) is None


# --------------------------------------------------------------------------- #
# BlenderPassSpec
# --------------------------------------------------------------------------- #
def test_spec_defaults():
    spec = bb.BlenderPassSpec(shot_id="shot-01")
    assert spec.fps == 24.0 and isinstance(spec.fps, float)
    assert spec.total_frames == 1
    assert spec.resolution == (1920, 1080)
    assert spec.passes == bb.BRIDGE_PASSES
    assert spec.camera_keyframes == ()
    assert spec.blocking_proxies == ()
    assert spec.output_dir == "control_passes"
    assert spec.frame_start == 1 and spec.frame_end == 1


def test_spec_is_frozen():
    spec = _spec()
    with pytest.raises(dataclasses.FrozenInstanceError):
        setattr(spec, "fps", 12)


def test_spec_normalizes_resolution_passes_and_output_dir():
    spec = _spec(resolution="1280x720", passes=["lineart", "depth"], output_dir=Path("./renders/./cp/"))
    assert spec.resolution == (1280, 720)
    assert spec.passes == ("depth", "lineart")
    assert spec.output_dir == "renders/cp"
    assert _spec(output_dir="a\\b").output_dir == "a/b"


def test_spec_normalizes_keyframes_sorted_with_defaults():
    spec = _spec(
        total_frames=10,
        camera_keyframes=[{"frame": 10, "lens": 35}, {"frame": 1, "location": (1, 2, 3)}],
    )
    first, last = spec.camera_keyframes
    assert first["frame"] == 1 and last["frame"] == 10
    assert first["location"] == [1.0, 2.0, 3.0]
    assert first["lens"] == bb.DEFAULT_LENS_MM
    assert last["lens"] == 35.0
    assert last["location"] == list(bb.DEFAULT_CAMERA_LOCATION)
    assert first["rotation_euler"] == list(bb.DEFAULT_CAMERA_ROTATION)
    assert math.isclose(first["rotation_euler"][0], math.pi / 2)


def test_spec_normalizes_proxies_preserving_order():
    spec = _spec(
        blocking_proxies=[
            {"name": "b2", "shape": "plane", "scale": [2, 2, 1]},
            {"name": "a1"},
        ]
    )
    assert [p["name"] for p in spec.blocking_proxies] == ["b2", "a1"]
    assert spec.blocking_proxies[0]["shape"] == "plane"
    assert spec.blocking_proxies[0]["scale"] == [2.0, 2.0, 1.0]
    assert spec.blocking_proxies[1]["shape"] == "cube"
    assert spec.blocking_proxies[1]["location"] == [0.0, 0.0, 0.0]


@pytest.mark.parametrize(
    "kw",
    [
        {"shot_id": ""},
        {"shot_id": "-bad"},
        {"shot_id": "has space"},
        {"shot_id": 5},
        {"fps": 0},
        {"fps": -1},
        {"fps": float("nan")},
        {"fps": float("inf")},
        {"fps": True},
        {"fps": "24"},
        {"total_frames": 0},
        {"total_frames": 1.5},
        {"total_frames": True},
        {"resolution": "1280*720"},
        {"resolution": (0, 10)},
        {"resolution": (10,)},
        {"resolution": (10.0, 10)},
        {"resolution": "10x0"},
        {"passes": ()},
        {"passes": "depth"},
        {"passes": ("clay",)},
        {"passes": ("depth", "depth")},
        {"output_dir": ""},
        {"output_dir": "/abs/out"},
        {"output_dir": "C:/out"},
        {"output_dir": "../out"},
        {"output_dir": "a/../../out"},
        {"output_dir": "."},
        {"output_dir": "x/" + "workspace" + "/y"},
        {"output_dir": 3},
        {"camera_keyframes": "x"},
        {"camera_keyframes": [1]},
        {"camera_keyframes": [{"location": [0, 0, 0]}]},
        {"camera_keyframes": [{"frame": 0}]},
        {"camera_keyframes": [{"frame": 25}]},
        {"camera_keyframes": [{"frame": True}]},
        {"camera_keyframes": [{"frame": 1}, {"frame": 1}]},
        {"camera_keyframes": [{"frame": 1, "lens": 0}]},
        {"camera_keyframes": [{"frame": 1, "location": [0, 0]}]},
        {"camera_keyframes": [{"frame": 1, "location": [0, 0, float("nan")]}]},
        {"camera_keyframes": [{"frame": 1, "bogus": 1}]},
        {"blocking_proxies": {}},
        {"blocking_proxies": ["x"]},
        {"blocking_proxies": [{"shape": "cube"}]},
        {"blocking_proxies": [{"name": "bad name"}]},
        {"blocking_proxies": [{"name": "a"}, {"name": "a"}]},
        {"blocking_proxies": [{"name": "a", "shape": "torus"}]},
        {"blocking_proxies": [{"name": "a", "scale": [1, 0, 1]}]},
        {"blocking_proxies": [{"name": "a", "scale": [1, -1, 1]}]},
        {"blocking_proxies": [{"name": "a", "rotation_euler": "xyz"}]},
        {"blocking_proxies": [{"name": "a", "extra": 1}]},
    ],
)
def test_spec_rejects_invalid(kw):
    with pytest.raises(ValueError):
        _spec(**kw)


def test_output_prefix_and_to_dict():
    spec = _spec(passes=("normal", "canny"), output_dir="cp")
    assert spec.output_prefix("normal") == "normal/S01_normal_"
    with pytest.raises(ValueError):
        spec.output_prefix("depth")
    d = spec.to_dict()
    assert d["outputs"] == {"normal": "normal/S01_normal_", "canny": "canny/S01_canny_"}
    assert d["frame_start"] == 1 and d["frame_end"] == 24
    assert d["output_dir"] == "cp"
    json.dumps(d, sort_keys=True)
    d["resolution"].append(1)
    assert spec.resolution == (640, 360)


def test_to_dict_returns_independent_nested_lists():
    spec = _spec(camera_keyframes=[{"frame": 1}], blocking_proxies=[{"name": "p"}])
    d = spec.to_dict()
    d["camera_keyframes"][0]["location"][0] = 99.0
    d["blocking_proxies"][0]["scale"][0] = 99.0
    assert spec.camera_keyframes[0]["location"][0] == bb.DEFAULT_CAMERA_LOCATION[0]
    assert spec.blocking_proxies[0]["scale"][0] == 1.0


# --------------------------------------------------------------------------- #
# generate_blender_script
# --------------------------------------------------------------------------- #
def test_generated_script_is_valid_python_and_passes_validation():
    script = bb.generate_blender_script(_spec())
    ast.parse(script)
    compile(script, "<generated>", "exec")
    assert bb.validate_blender_script(script) == []
    assert script.endswith("\n")


def test_generated_script_is_deterministic():
    a = bb.generate_blender_script(_spec(passes=("lineart", "depth")))
    b = bb.generate_blender_script(_spec(passes=("depth", "lineart")))
    assert a == b


def test_generated_script_markers_and_embedded_spec():
    spec = _spec(passes=("canny", "normal"), total_frames=12, fps=23.976)
    script = bb.generate_blender_script(spec)
    assert f"{bb.SCRIPT_MARKER} shot_id=S01" in script
    assert f"{bb.PASS_MARKER_PREFIX} normal" in script
    assert f"{bb.PASS_MARKER_PREFIX} canny" in script
    assert f"{bb.PASS_MARKER_PREFIX} depth" not in script
    data = _embedded_spec(script)
    assert data == spec.to_dict()
    assert data["fps"] == 23.976
    assert data["frame_end"] == 12


def test_generated_script_configures_scene_camera_proxies_and_outputs():
    spec = _spec(
        camera_keyframes=[{"frame": 1}, {"frame": 24, "location": [3, -4, 2]}],
        blocking_proxies=[{"name": "wall", "shape": "cube"}, {"name": "pillar", "shape": "cylinder"}],
        output_dir="renders/control",
    )
    script = bb.generate_blender_script(spec)
    for needle in (
        "import bpy",
        "scene.render.fps",
        "scene.render.resolution_x",
        "scene.render.resolution_y",
        "scene.frame_start",
        "scene.frame_end",
        "keyframe_insert",
        "primitive_cube_add",
        "primitive_cylinder_add",
        "CompositorNodeOutputFile",
        "CompositorNodeNormalize",
        "CompositorNodeFilter",
        'bpy.ops.render.render(animation=True)',
        '"--base-dir"',
    ):
        assert needle in script, needle
    data = _embedded_spec(script)
    assert data["output_dir"] == "renders/control"
    assert [k["frame"] for k in data["camera_keyframes"]] == [1, 24]
    assert [p["name"] for p in data["blocking_proxies"]] == ["wall", "pillar"]
    for p in bb.BRIDGE_PASSES:
        assert data["outputs"][p] == f"{p}/S01_{p}_"
        assert not data["outputs"][p].startswith("/")


def test_generated_script_has_no_absolute_or_workspace_paths():
    script = bb.generate_blender_script(_spec(output_dir="out"))
    assert "/workspace/" not in script
    for node in ast.walk(ast.parse(script)):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            assert not node.value.startswith("/"), node.value


def test_generate_rejects_non_spec():
    with pytest.raises(TypeError):
        bb.generate_blender_script(cast(Any, {"shot_id": "S01"}))


@pytest.mark.parametrize("passes", [("depth",), ("normal",), ("canny",), ("lineart",), bb.BRIDGE_PASSES])
def test_generate_for_each_pass_subset(passes):
    script = bb.generate_blender_script(_spec(passes=passes))
    assert bb.validate_blender_script(script) == []
    for p in passes:
        assert f"{bb.PASS_MARKER_PREFIX} {p}\n" in script


# --------------------------------------------------------------------------- #
# build_blender_command
# --------------------------------------------------------------------------- #
def test_build_command_without_blend_file():
    assert bb.build_blender_command("scripts/render.py") == [
        "blender",
        "--background",
        "--python",
        "scripts/render.py",
    ]


def test_build_command_with_blend_file_and_custom_bin():
    cmd = bb.build_blender_command(Path("scripts/render.py"), blender_bin="blender4", blend_file=Path("scenes/s.blend"))
    assert cmd == ["blender4", "--background", "scenes/s.blend", "--python", "scripts/render.py"]


def test_build_command_is_keyword_only_for_options():
    with pytest.raises(TypeError):
        cast(Any, bb.build_blender_command)("a.py", "blender")


@pytest.mark.parametrize(
    ("args", "kw"),
    [
        (("",), {}),
        ((None,), {}),
        (("a.py",), {"blender_bin": ""}),
        (("a.py",), {"blender_bin": None}),
        (("a.py",), {"blend_file": "scene.obj"}),
        (("a.py",), {"blend_file": ""}),
        (("/" + "workspace/x/a.py",), {}),
        (("a.py",), {"blend_file": "/" + "workspace/x/s.blend"}),
    ],
)
def test_build_command_rejects_invalid(args, kw):
    with pytest.raises(ValueError):
        bb.build_blender_command(*args, **kw)


# --------------------------------------------------------------------------- #
# validate_blender_script
# --------------------------------------------------------------------------- #
def test_validate_reports_syntax_error():
    problems = bb.validate_blender_script("def broken(:\n")
    assert len(problems) == 1 and problems[0].startswith("syntax error")


def test_validate_rejects_non_string():
    assert bb.validate_blender_script(cast(Any, None)) == ["script_text must be a string"]


def test_validate_detects_workspace_path():
    script = bb.generate_blender_script(_spec())
    bad = script + '\nOUT = "/' + 'workspace/project/out"\n'
    problems = bb.validate_blender_script(bad)
    assert any("hardcoded /workspace/ path" in p for p in problems)


def test_validate_detects_absolute_path():
    script = bb.generate_blender_script(_spec())
    problems = bb.validate_blender_script(script + '\nOUT = "/tmp/out"\n')
    assert any(p.startswith("absolute path") for p in problems)
    problems = bb.validate_blender_script(script + '\nOUT = "C:/tmp/out"\n')
    assert any(p.startswith("absolute path") for p in problems)


def test_validate_detects_missing_markers_and_bpy():
    problems = bb.validate_blender_script("x = 1\n")
    assert "script does not import bpy" in problems
    assert any("missing bridge marker" in p for p in problems)
    assert any("missing required pass markers" in p for p in problems)


def test_validate_detects_unknown_pass_marker():
    script = bb.generate_blender_script(_spec(passes=("depth",)))
    problems = bb.validate_blender_script(script.replace("ANIMEPIPE_PASS: depth", "ANIMEPIPE_PASS: clay"))
    assert any("unknown pass marker 'clay'" in p for p in problems)


def test_validate_accepts_from_import_bpy():
    script = bb.generate_blender_script(_spec()).replace("import bpy\n", "from bpy import context\n", 1)
    assert "script does not import bpy" not in bb.validate_blender_script(script)
