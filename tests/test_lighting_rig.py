"""Tests for the deterministic lighting rig spec compiler and Blender script export.

Pure data and offline: a stub bpy module is injected only to execute the
generated Blender script in-process; no Blender binary and no network.
"""

from __future__ import annotations

import ast
import json
import math
import re
import sys
import types
from pathlib import Path

import pytest

from animepipe.blueprint_3d import lighting_rig as lr
from tests.private_term_hashes import contains_private_term

MODULE_PATH = Path(lr.__file__).resolve()
PRESETS = ("three_point", "three_point_soft", "moody_low_key", "moody_silhouette", "moody_moonlit")


def _aim_direction(rot):
    rx, _ry, rz = rot
    v = (0.0, 0.0, -1.0)
    y = v[1] * math.cos(rx) - v[2] * math.sin(rx)
    z = v[1] * math.sin(rx) + v[2] * math.cos(rx)
    x = v[0]
    return (x * math.cos(rz) - y * math.sin(rz), x * math.sin(rz) + y * math.cos(rz), z)


# --------------------------------------------------------------------------- #
# Public API
# --------------------------------------------------------------------------- #
def test_all_exports_exact():
    assert lr.__all__ == [
        "LightSpec",
        "LightingRig",
        "LIGHTING_PRESETS",
        "build_lighting_rig",
        "export_blender_lighting_script",
    ]
    for name in lr.__all__:
        assert hasattr(lr, name)


def test_presets_registry():
    assert tuple(lr.LIGHTING_PRESETS) == PRESETS
    with pytest.raises(TypeError):
        lr.LIGHTING_PRESETS["x"] = {}
    for name, spec in lr.LIGHTING_PRESETS.items():
        assert spec["lights"], name
        assert isinstance(spec["description"], str)


@pytest.mark.parametrize("preset", PRESETS)
def test_build_each_preset(preset):
    rig = lr.build_lighting_rig(preset)
    assert isinstance(rig, lr.LightingRig)
    assert rig.preset == preset
    assert rig.rig_id == preset
    assert len(rig.lights) == len(lr.LIGHTING_PRESETS[preset]["lights"])
    assert all(isinstance(light, lr.LightSpec) for light in rig.lights)


def test_default_preset_is_three_point():
    rig = lr.build_lighting_rig()
    assert rig.preset == "three_point"
    assert [light.role for light in rig.lights] == ["key", "fill", "rim"]
    assert rig.light_by_role("key")[0].name == "key"
    assert rig.light_by_role("practical") == ()


@pytest.mark.parametrize("preset", PRESETS)
def test_preset_lights_aim_at_target(preset):
    rig = lr.build_lighting_rig(preset, target=(1.0, 2.0, 0.5))
    for light in rig.lights:
        d = [rig.target[i] - light.location[i] for i in range(3)]
        n = math.sqrt(sum(c * c for c in d))
        aim = _aim_direction(light.rotation_euler)
        for i in range(3):
            assert aim[i] == pytest.approx(d[i] / n, abs=1e-5)


def test_three_point_key_is_camera_left():
    rig = lr.build_lighting_rig("three_point")
    key = rig.light_by_role("key")[0]
    fill = rig.light_by_role("fill")[0]
    rim = rig.light_by_role("rim")[0]
    assert key.location[0] < 0 < fill.location[0]
    assert key.location[1] < rig.target[1] and fill.location[1] < rig.target[1]
    assert rim.location[1] > rig.target[1]
    assert key.energy > fill.energy


def test_moody_presets_have_dimmer_world_than_three_point():
    base = lr.build_lighting_rig("three_point").world_strength
    for preset in ("moody_low_key", "moody_silhouette", "moody_moonlit"):
        assert lr.build_lighting_rig(preset).world_strength < base


def test_deterministic_output():
    a = lr.build_lighting_rig("moody_low_key", rotation_deg=17.5, scale=1.3)
    b = lr.build_lighting_rig("moody_low_key", rotation_deg=17.5, scale=1.3)
    assert a == b
    assert a.to_json() == b.to_json()
    assert lr.export_blender_lighting_script(a) == lr.export_blender_lighting_script(b)


def test_to_dict_and_json_roundtrip():
    rig = lr.build_lighting_rig("three_point_soft", rig_id="rig_a")
    data = rig.to_dict()
    assert json.loads(rig.to_json()) == data
    assert list(data) == sorted(data)
    assert data["rig_id"] == "rig_a"
    assert rig.to_json().endswith("\n")


def test_scale_changes_distance_and_size_not_energy():
    base = lr.build_lighting_rig("three_point")
    big = lr.build_lighting_rig("three_point", scale=2.0)
    for a, b in zip(base.lights, big.lights):
        da = math.dist(a.location, base.target)
        db = math.dist(b.location, big.target)
        assert db == pytest.approx(2.0 * da, rel=1e-5)
        assert b.size == pytest.approx(2.0 * a.size)
        assert b.energy == a.energy


def test_rotation_rotates_about_vertical_axis():
    base = lr.build_lighting_rig("three_point")
    turned = lr.build_lighting_rig("three_point", rotation_deg=90.0)
    for a, b in zip(base.lights, turned.lights):
        ax, ay = a.location[0] - base.target[0], a.location[1] - base.target[1]
        bx, by = b.location[0] - turned.target[0], b.location[1] - turned.target[1]
        assert bx == pytest.approx(-ay, abs=1e-5)
        assert by == pytest.approx(ax, abs=1e-5)
        assert b.location[2] == pytest.approx(a.location[2])


def test_target_translation_moves_lights():
    base = lr.build_lighting_rig("three_point")
    moved = lr.build_lighting_rig("three_point", target=(10.0, 0.0, 1.0))
    for a, b in zip(base.lights, moved.lights):
        assert b.location[0] == pytest.approx(a.location[0] + 10.0)
        assert b.location[1:] == pytest.approx(a.location[1:])


def test_energy_scale():
    base = lr.build_lighting_rig("three_point")
    half = lr.build_lighting_rig("three_point", energy_scale=0.5)
    for a, b in zip(base.lights, half.lights):
        assert b.energy == pytest.approx(a.energy * 0.5)
    assert half.world_strength == pytest.approx(base.world_strength * 0.5)
    dark = lr.build_lighting_rig("three_point", energy_scale=0)
    assert all(light.energy == 0.0 for light in dark.lights)


def test_extra_lights_mapping_and_spec():
    spec = lr.LightSpec(name="candle", role="practical", light_type="POINT", energy=20.0)
    mapping = {"name": "amb", "role": "ambient", "light_type": "AREA", "energy": 5.0}
    rig = lr.build_lighting_rig("three_point", extra_lights=[spec, mapping])
    assert [light.name for light in rig.lights][-2:] == ["candle", "amb"]
    amb = rig.lights[-1]
    d = [rig.target[i] - amb.location[i] for i in range(3)]
    n = math.sqrt(sum(c * c for c in d))
    aim = _aim_direction(amb.rotation_euler)
    for i in range(3):
        assert aim[i] == pytest.approx(d[i] / n, abs=1e-5)


def test_extra_light_duplicate_name_rejected():
    with pytest.raises(lr.LightingRigError, match="unique"):
        lr.build_lighting_rig("three_point", extra_lights=[{"name": "key", "role": "key", "light_type": "AREA", "energy": 1}])


@pytest.mark.parametrize(
    "bad",
    [
        {"name": "x", "role": "key", "light_type": "AREA"},
        {"name": "x", "role": "key", "light_type": "AREA", "energy": 1, "bogus": 1},
        {"name": "x", "role": "laser", "light_type": "AREA", "energy": 1},
        "not a light",
    ],
)
def test_extra_light_invalid(bad):
    with pytest.raises(lr.LightingRigError):
        lr.build_lighting_rig("three_point", extra_lights=[bad])


@pytest.mark.parametrize(
    "kwargs",
    [
        {"preset": "nope"},
        {"preset": 3},
        {"scale": 0},
        {"scale": -1},
        {"scale": float("nan")},
        {"rotation_deg": float("inf")},
        {"energy_scale": -0.1},
        {"target": (0, 0)},
        {"target": (0, 0, "a")},
        {"rig_id": "bad id"},
        {"rig_id": ""},
        {"extra_lights": "abc"},
        {"allow_paid": True},
    ],
)
def test_build_invalid_inputs(kwargs):
    preset = kwargs.pop("preset", "three_point")
    with pytest.raises(lr.LightingRigError):
        lr.build_lighting_rig(preset, **kwargs)


@pytest.mark.parametrize(
    "kwargs",
    [
        {"name": "a b"},
        {"role": "hero"},
        {"light_type": "LASER"},
        {"energy": -1},
        {"energy": True},
        {"color": (1.2, 0, 0)},
        {"color": (1, 0)},
        {"location": (0, 0)},
        {"rotation_euler": (0, float("nan"), 0)},
        {"size": 0},
        {"cast_shadow": 1},
    ],
)
def test_light_spec_validation(kwargs):
    base = {"name": "k", "role": "key", "light_type": "AREA", "energy": 1.0}
    base.update(kwargs)
    with pytest.raises(lr.LightingRigError):
        lr.LightSpec(**base)


def test_light_spec_is_frozen_and_normalises():
    light = lr.LightSpec(name="k", role="key", light_type="AREA", energy=1, location=(-0.0, 1, 2))
    assert math.copysign(1.0, light.location[0]) == 1.0
    with pytest.raises(Exception):
        light.energy = 2


@pytest.mark.parametrize(
    "kwargs",
    [
        {"lights": ()},
        {"lights": ("x",)},
        {"lights": "abc"},
        {"world_color": (-1, 0, 0)},
        {"world_strength": -1},
        {"preset": ""},
        {"rig_id": "/abs"},
    ],
)
def test_rig_validation(kwargs):
    light = lr.LightSpec(name="k", role="key", light_type="AREA", energy=1.0)
    base = {"rig_id": "r", "preset": "three_point", "lights": (light,)}
    base.update(kwargs)
    with pytest.raises(lr.LightingRigError):
        lr.LightingRig(**base)


def test_rig_duplicate_names_rejected():
    light = lr.LightSpec(name="k", role="key", light_type="AREA", energy=1.0)
    with pytest.raises(lr.LightingRigError, match="unique"):
        lr.LightingRig(rig_id="r", preset="p", lights=(light, light))


# --------------------------------------------------------------------------- #
# Blender script export
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("preset", PRESETS)
def test_export_script_is_valid_python(preset):
    script = lr.export_blender_lighting_script(lr.build_lighting_rig(preset))
    ast.parse(script)
    compile(script, "lighting", "exec")
    assert "import bpy" in script
    assert f"preset={preset}" in script
    assert "save" not in script.lower()


def test_export_rejects_non_rig_and_paid():
    with pytest.raises(lr.LightingRigError):
        lr.export_blender_lighting_script({"rig": 1})
    with pytest.raises(lr.LightingRigError, match="allow_paid"):
        lr.export_blender_lighting_script(lr.build_lighting_rig(), allow_paid=True)


class _FakeLights(dict):
    def __init__(self):
        super().__init__()
        self.removed = []

    def new(self, name, type):
        data = types.SimpleNamespace(
            name=name, type=type, users=1, energy=0.0, color=None, use_shadow=True,
            shape=None, size=0.0, angle=0.0, shadow_soft_size=0.0,
        )
        self[name] = data
        return data

    def remove(self, data):
        self.removed.append(data.name)
        self.pop(data.name, None)


class _FakeObjects(dict):
    def new(self, name, object_data):
        obj = types.SimpleNamespace(
            name=name, data=object_data, location=None, rotation_mode=None, rotation_euler=None
        )
        self[name] = obj
        return obj

    def remove(self, obj, do_unlink=True):
        obj.data.users -= 1
        self.pop(obj.name, None)


class _FakeCollection:
    def __init__(self, name):
        self.name = name
        self.objects = []
        self.children = _FakeChildren()


class _FakeChildren(list):
    def link(self, coll):
        self.append(coll)


class _FakeCollections(dict):
    def new(self, name):
        coll = _FakeCollection(name)
        self[name] = coll
        return coll

    def remove(self, coll):
        self.pop(coll.name, None)
        for other in [self.root, *self.values()]:
            if coll in other.children:
                other.children.remove(coll)


class _LinkList(list):
    def link(self, obj):
        self.append(obj)


def _make_fake_bpy():
    bpy = types.ModuleType("bpy")
    lights = _FakeLights()
    objects = _FakeObjects()
    collections = _FakeCollections()
    root = _FakeCollection("root")
    collections.root = root
    orig_new = collections.new

    def new_coll(name):
        coll = orig_new(name)
        coll.objects = _LinkList()
        return coll

    collections.new = new_coll
    bg = types.SimpleNamespace(inputs={"Color": types.SimpleNamespace(default_value=None),
                                       "Strength": types.SimpleNamespace(default_value=None)})
    world = types.SimpleNamespace(
        use_nodes=False,
        node_tree=types.SimpleNamespace(nodes={"Background": bg}),
    )
    scene = types.SimpleNamespace(collection=root, world=world)
    bpy.data = types.SimpleNamespace(lights=lights, objects=objects, collections=collections,
                                     worlds=types.SimpleNamespace(new=lambda name: world))
    bpy.context = types.SimpleNamespace(scene=scene)
    bpy.types = types.SimpleNamespace(Light=types.SimpleNamespace)
    return bpy, scene, bg


@pytest.mark.parametrize("preset", PRESETS)
def test_generated_script_builds_rig_with_stub_bpy(monkeypatch, preset):
    rig = lr.build_lighting_rig(preset)
    bpy, scene, bg = _make_fake_bpy()
    monkeypatch.setitem(sys.modules, "bpy", bpy)
    ns = {"__name__": "__main__"}
    exec(compile(lr.export_blender_lighting_script(rig), "lighting", "exec"), ns)
    coll = bpy.data.collections["animepipe_lighting_" + rig.rig_id]
    assert len(coll.objects) == len(rig.lights)
    assert coll in scene.collection.children
    for obj, light in zip(coll.objects, rig.lights):
        assert obj.data.type == light.light_type
        assert obj.data.energy == light.energy
        assert tuple(obj.data.color) == tuple(light.color)
        assert obj.data.use_shadow == light.cast_shadow
        assert tuple(obj.location) == tuple(light.location)
        assert tuple(obj.rotation_euler) == tuple(light.rotation_euler)
        if light.light_type == "SUN":
            assert obj.data.angle == pytest.approx(math.radians(light.size))
    assert tuple(bg.inputs["Color"].default_value) == tuple(rig.world_color) + (1.0,)
    assert bg.inputs["Strength"].default_value == rig.world_strength
    # Re-running is idempotent: the collection is rebuilt, not duplicated.
    ns["build_rig"]()
    assert len(scene.collection.children) == 1
    assert len(bpy.data.objects) == len(rig.lights)
    assert len(bpy.data.lights) == len(rig.lights)


def test_generated_script_creates_world_when_missing(monkeypatch):
    rig = lr.build_lighting_rig("moody_moonlit")
    bpy, scene, _bg = _make_fake_bpy()
    scene.world = None
    monkeypatch.setitem(sys.modules, "bpy", bpy)
    exec(compile(lr.export_blender_lighting_script(rig), "lighting", "exec"), {"__name__": "__main__"})
    assert scene.world is not None and scene.world.use_nodes is True


# --------------------------------------------------------------------------- #
# Guardrails
# --------------------------------------------------------------------------- #
def test_module_is_stdlib_only_and_offline():
    tree = ast.parse(MODULE_PATH.read_text(encoding="utf-8"))
    allowed = {
        "__future__", "ast", "json", "math", "pprint", "re", "collections", "dataclasses",
        "types", "typing",
    }
    found = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            found.update(a.name.split(".")[0] for a in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
            found.add(node.module.split(".")[0])
    assert found <= allowed, found - allowed


def test_sources_have_no_private_retired_or_host_terms():
    retired = ["ani" + "mpipe", "shot" + "manifest", "sheet" + "manifest", "i" + "gs"]
    hosts = ["/" + "work" + "space/", "/" + "home" + "/box"]
    for path in (MODULE_PATH, Path(__file__).resolve()):
        text = path.read_text(encoding="utf-8")
        assert not contains_private_term(text)
        words = set(re.findall(r"[a-z0-9]+", text.lower()))
        for term in retired:
            assert term not in words
        for host in hosts:
            assert host not in text
        assert not re.search(r"#\s*(noqa|type:\s*ignore|pragma)", text, re.IGNORECASE)


def test_open_calls_use_explicit_encoding():
    for path in (MODULE_PATH, Path(__file__).resolve()):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and getattr(node.func, "id", None) == "open":
                assert any(k.arg == "encoding" for k in node.keywords)
