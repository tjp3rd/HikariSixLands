"""Deterministic 3-point and moody lighting rig spec compiler with Blender script export.

Pure standard library, pure data, zero network access and zero spend. A rig is a
frozen specification (a tuple of LightSpec plus world background settings) built
from a named preset in LIGHTING_PRESETS, optionally scaled, rotated about the
vertical axis and re-aimed at a subject target. export_blender_lighting_script
turns a rig into a deterministic, self-contained Blender Python script (plain
Python, verified with ast.parse) that imports bpy only when Blender runs it.

Coordinate convention: right-handed, Z up. Azimuth 0 degrees is the camera side
(-Y), positive azimuth turns toward +X (camera right). Elevation is degrees above
the horizontal plane through the subject target.

Determinism rules:
* Floats are rounded to 6 decimals and -0.0 is normalised to 0.0.
* Lights keep preset order; custom lights are appended in the given order.
* Serialised dicts and JSON use sorted keys.
* No randomness, clocks, environment reads or file I/O inside the compiler.
"""

from __future__ import annotations

import ast
import pprint
import json
import math
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from types import MappingProxyType
from typing import Any

LIGHT_TYPES = ("AREA", "POINT", "SPOT", "SUN")
LIGHT_ROLES = ("key", "fill", "rim", "bounce", "practical", "ambient")

_ROUND_DIGITS = 6
_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")
_COLLECTION_PREFIX = "animepipe_lighting_"
_SCRIPT_MARKER = "ANIMEPIPE_LIGHTING_RIG"

__all__ = [
    "LightSpec",
    "LightingRig",
    "LIGHTING_PRESETS",
    "build_lighting_rig",
    "export_blender_lighting_script",
]


class LightingRigError(ValueError):
    """Raised when lighting rig inputs are invalid."""


# --------------------------------------------------------------------------- #
# Validation helpers
# --------------------------------------------------------------------------- #
def _round(value: float) -> float:
    r = round(float(value), _ROUND_DIGITS)
    return 0.0 if r == 0.0 else r


def _finite(name: str, value: Any) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise LightingRigError(f"{name} must be a number, got {value!r}")
    fvalue = float(value)
    if not math.isfinite(fvalue):
        raise LightingRigError(f"{name} must be finite, got {value!r}")
    return fvalue


def _vec3(name: str, value: Any) -> tuple[float, float, float]:
    if isinstance(value, (str, bytes)) or not isinstance(value, Sequence) or len(value) != 3:
        raise LightingRigError(f"{name} must be a sequence of 3 numbers")
    x, y, z = (_finite(f"{name}[{i}]", v) for i, v in enumerate(value))
    return (x, y, z)


def _color(name: str, value: Any) -> tuple[float, float, float]:
    rgb = _vec3(name, value)
    if any(c < 0.0 or c > 1.0 for c in rgb):
        raise LightingRigError(f"{name} components must be within [0, 1]")
    return tuple(_round(c) for c in rgb)


def _non_negative(name: str, value: Any) -> float:
    fvalue = _finite(name, value)
    if fvalue < 0.0:
        raise LightingRigError(f"{name} must be >= 0")
    return _round(fvalue)


def _positive(name: str, value: Any) -> float:
    fvalue = _finite(name, value)
    if fvalue <= 0.0:
        raise LightingRigError(f"{name} must be > 0")
    return _round(fvalue)


def _name(name: str, value: Any) -> str:
    if not isinstance(value, str) or not _NAME_RE.match(value):
        raise LightingRigError(
            f"{name} must be 1-64 chars of letters, digits, '_', '.' or '-', "
            "starting with a letter or digit"
        )
    return value


def _bool(name: str, value: Any) -> bool:
    if not isinstance(value, bool):
        raise LightingRigError(f"{name} must be a bool")
    return value


def _check_paid(allow_paid: Any) -> None:
    if allow_paid is not False:
        raise LightingRigError("allow_paid must be False: lighting rig compilation is $0 local only")


# --------------------------------------------------------------------------- #
# Geometry
# --------------------------------------------------------------------------- #
def _spherical_location(
    target: tuple[float, float, float], azimuth_deg: float, elevation_deg: float, distance: float
) -> tuple[float, float, float]:
    az = math.radians(azimuth_deg)
    el = math.radians(elevation_deg)
    horiz = distance * math.cos(el)
    return (
        _round(target[0] + horiz * math.sin(az)),
        _round(target[1] - horiz * math.cos(az)),
        _round(target[2] + distance * math.sin(el)),
    )


def _look_at_euler(
    location: tuple[float, float, float], target: tuple[float, float, float]
) -> tuple[float, float, float]:
    """XYZ Euler (radians) that aims a Blender light/camera local -Z axis at target."""
    dx, dy, dz = (target[i] - location[i] for i in range(3))
    horiz = math.hypot(dx, dy)
    if horiz == 0.0 and dz == 0.0:
        return (0.0, 0.0, 0.0)
    rx = math.atan2(horiz, -dz)
    rz = math.atan2(-dx, dy)
    return (_round(rx), 0.0, _round(rz))


# --------------------------------------------------------------------------- #
# Data types
# --------------------------------------------------------------------------- #
@dataclass(frozen=True)
class LightSpec:
    """One light in a rig.

    location and rotation_euler are world-space (rotation in radians, XYZ order).
    size is the area-light edge length or the point/spot shadow softness radius
    (scene units); for SUN lights it is the angular diameter in degrees.
    """

    name: str
    role: str
    light_type: str
    energy: float
    color: tuple[float, float, float] = (1.0, 1.0, 1.0)
    location: tuple[float, float, float] = (0.0, -4.0, 3.0)
    rotation_euler: tuple[float, float, float] = (0.0, 0.0, 0.0)
    size: float = 1.0
    cast_shadow: bool = True

    def __post_init__(self) -> None:
        object.__setattr__(self, "name", _name("name", self.name))
        if self.role not in LIGHT_ROLES:
            raise LightingRigError(f"role must be one of {LIGHT_ROLES}, got {self.role!r}")
        if self.light_type not in LIGHT_TYPES:
            raise LightingRigError(
                f"light_type must be one of {LIGHT_TYPES}, got {self.light_type!r}"
            )
        object.__setattr__(self, "energy", _non_negative("energy", self.energy))
        object.__setattr__(self, "color", _color("color", self.color))
        loc = _vec3("location", self.location)
        object.__setattr__(self, "location", tuple(_round(v) for v in loc))
        rot = _vec3("rotation_euler", self.rotation_euler)
        object.__setattr__(self, "rotation_euler", tuple(_round(v) for v in rot))
        object.__setattr__(self, "size", _positive("size", self.size))
        object.__setattr__(self, "cast_shadow", _bool("cast_shadow", self.cast_shadow))

    def to_dict(self) -> dict[str, Any]:
        """JSON-serialisable dict of this light (lists for vectors)."""
        return {
            "cast_shadow": self.cast_shadow,
            "color": list(self.color),
            "energy": self.energy,
            "light_type": self.light_type,
            "location": list(self.location),
            "name": self.name,
            "role": self.role,
            "rotation_euler": list(self.rotation_euler),
            "size": self.size,
        }


_LIGHT_KEYS = frozenset(
    {
        "name",
        "role",
        "light_type",
        "energy",
        "color",
        "location",
        "rotation_euler",
        "size",
        "cast_shadow",
    }
)


@dataclass(frozen=True)
class LightingRig:
    """A complete lighting rig specification."""

    rig_id: str
    preset: str
    lights: tuple[LightSpec, ...]
    world_color: tuple[float, float, float] = (0.05, 0.05, 0.06)
    world_strength: float = 0.3
    target: tuple[float, float, float] = (0.0, 0.0, 1.0)

    def __post_init__(self) -> None:
        object.__setattr__(self, "rig_id", _name("rig_id", self.rig_id))
        if not isinstance(self.preset, str) or not self.preset:
            raise LightingRigError("preset must be a non-empty string")
        if isinstance(self.lights, (str, bytes)) or not isinstance(self.lights, Sequence):
            raise LightingRigError("lights must be a sequence of LightSpec")
        lights = tuple(self.lights)
        if not lights:
            raise LightingRigError("lights must contain at least one LightSpec")
        for i, light in enumerate(lights):
            if not isinstance(light, LightSpec):
                raise LightingRigError(f"lights[{i}] must be a LightSpec")
        names = [light.name for light in lights]
        if len(set(names)) != len(names):
            raise LightingRigError("light names must be unique within a rig")
        object.__setattr__(self, "lights", lights)
        object.__setattr__(self, "world_color", _color("world_color", self.world_color))
        object.__setattr__(
            self, "world_strength", _non_negative("world_strength", self.world_strength)
        )
        tgt = _vec3("target", self.target)
        object.__setattr__(self, "target", tuple(_round(v) for v in tgt))

    def light_by_role(self, role: str) -> tuple[LightSpec, ...]:
        """All lights with the given role, in rig order."""
        return tuple(light for light in self.lights if light.role == role)

    def to_dict(self) -> dict[str, Any]:
        """JSON-serialisable dict of this rig."""
        return {
            "lights": [light.to_dict() for light in self.lights],
            "preset": self.preset,
            "rig_id": self.rig_id,
            "target": list(self.target),
            "world_color": list(self.world_color),
            "world_strength": self.world_strength,
        }

    def to_json(self) -> str:
        """Deterministic JSON (sorted keys, 2-space indent, trailing newline)."""
        return json.dumps(self.to_dict(), indent=2, sort_keys=True) + "\n"


# --------------------------------------------------------------------------- #
# Presets (spherical placement around the subject target)
# --------------------------------------------------------------------------- #
def _preset_light(
    name: str,
    role: str,
    light_type: str,
    energy: float,
    color: tuple[float, float, float],
    azimuth_deg: float,
    elevation_deg: float,
    distance: float,
    size: float,
    cast_shadow: bool = True,
) -> Mapping[str, Any]:
    return MappingProxyType(
        {
            "name": name,
            "role": role,
            "light_type": light_type,
            "energy": energy,
            "color": color,
            "azimuth_deg": azimuth_deg,
            "elevation_deg": elevation_deg,
            "distance": distance,
            "size": size,
            "cast_shadow": cast_shadow,
        }
    )


LIGHTING_PRESETS: Mapping[str, Mapping[str, Any]] = MappingProxyType(
    {
        "three_point": MappingProxyType(
            {
                "description": "Balanced classic key, fill and rim lighting.",
                "world_color": (0.05, 0.05, 0.06),
                "world_strength": 0.3,
                "lights": (
                    _preset_light("key", "key", "AREA", 800.0, (1.0, 0.95, 0.88), -40.0, 40.0, 4.0, 1.5),
                    _preset_light("fill", "fill", "AREA", 200.0, (0.88, 0.92, 1.0), 45.0, 15.0, 4.5, 3.0, False),
                    _preset_light("rim", "rim", "SPOT", 600.0, (1.0, 1.0, 1.0), 160.0, 50.0, 4.0, 0.6),
                ),
            }
        ),
        "three_point_soft": MappingProxyType(
            {
                "description": "Soft, large-source three-point lighting with gentle shadows.",
                "world_color": (0.08, 0.08, 0.09),
                "world_strength": 0.5,
                "lights": (
                    _preset_light("key", "key", "AREA", 600.0, (1.0, 0.97, 0.92), -35.0, 35.0, 4.0, 3.0),
                    _preset_light("fill", "fill", "AREA", 300.0, (0.92, 0.95, 1.0), 50.0, 10.0, 4.5, 4.0, False),
                    _preset_light("rim", "rim", "AREA", 400.0, (1.0, 1.0, 1.0), 170.0, 45.0, 4.0, 2.0),
                ),
            }
        ),
        "moody_low_key": MappingProxyType(
            {
                "description": "Low-key moody look: hard side key, minimal cool fill, dim world.",
                "world_color": (0.01, 0.012, 0.02),
                "world_strength": 0.08,
                "lights": (
                    _preset_light("key", "key", "SPOT", 900.0, (1.0, 0.9, 0.75), -80.0, 30.0, 3.5, 0.5),
                    _preset_light("fill", "fill", "AREA", 40.0, (0.6, 0.7, 1.0), 60.0, 5.0, 5.0, 4.0, False),
                    _preset_light("rim", "rim", "SPOT", 500.0, (0.8, 0.85, 1.0), 150.0, 40.0, 4.0, 0.4),
                ),
            }
        ),
        "moody_silhouette": MappingProxyType(
            {
                "description": "Backlit silhouette: strong rear rim, faint front bounce.",
                "world_color": (0.015, 0.015, 0.02),
                "world_strength": 0.1,
                "lights": (
                    _preset_light("back", "rim", "AREA", 1200.0, (1.0, 0.92, 0.8), 180.0, 20.0, 5.0, 3.0),
                    _preset_light("bounce", "bounce", "AREA", 30.0, (0.7, 0.75, 0.9), 0.0, -10.0, 4.0, 5.0, False),
                ),
            }
        ),
        "moody_moonlit": MappingProxyType(
            {
                "description": "Cool moonlit night: high directional key, cold ambient world.",
                "world_color": (0.02, 0.03, 0.06),
                "world_strength": 0.2,
                "lights": (
                    _preset_light("moon", "key", "SUN", 3.0, (0.7, 0.8, 1.0), -120.0, 55.0, 10.0, 0.53),
                    _preset_light("fill", "fill", "AREA", 60.0, (0.5, 0.6, 0.9), 40.0, 10.0, 5.0, 5.0, False),
                    _preset_light("rim", "rim", "SPOT", 300.0, (0.75, 0.85, 1.0), 140.0, 35.0, 4.5, 0.5),
                ),
            }
        ),
    }
)


def _coerce_light(index: int, item: Any, target: tuple[float, float, float]) -> LightSpec:
    if isinstance(item, LightSpec):
        return item
    if not isinstance(item, Mapping):
        raise LightingRigError(f"extra_lights[{index}] must be a LightSpec or mapping")
    unknown = set(item) - _LIGHT_KEYS
    if unknown:
        raise LightingRigError(f"extra_lights[{index}] has unknown keys: {sorted(map(str, unknown))}")
    missing = {"name", "role", "light_type", "energy"} - set(item)
    if missing:
        raise LightingRigError(f"extra_lights[{index}] missing keys: {sorted(missing)}")
    kwargs = dict(item)
    if "location" not in kwargs:
        kwargs["location"] = (target[0], target[1] - 4.0, target[2] + 2.0)
    if "rotation_euler" not in kwargs:
        kwargs["rotation_euler"] = _look_at_euler(_vec3("location", kwargs["location"]), target)
    try:
        return LightSpec(**kwargs)
    except TypeError as exc:
        raise LightingRigError(f"extra_lights[{index}] is invalid: {exc}") from exc


def build_lighting_rig(
    preset: str = "three_point",
    *,
    rig_id: str | None = None,
    target: Sequence[float] = (0.0, 0.0, 1.0),
    scale: float = 1.0,
    rotation_deg: float = 0.0,
    energy_scale: float = 1.0,
    extra_lights: Sequence[LightSpec | Mapping[str, Any]] = (),
    allow_paid: bool = False,
) -> LightingRig:
    """Build a deterministic LightingRig from a named preset.

    scale multiplies each preset light's distance from target and its size.
    rotation_deg rotates every preset light around the vertical axis through
    target (positive turns toward +X). energy_scale multiplies preset energies
    and the world strength. extra_lights are appended after the preset lights;
    a mapping without location/rotation_euler is placed on the camera side and
    aimed at target.
    """
    _check_paid(allow_paid)
    if not isinstance(preset, str) or preset not in LIGHTING_PRESETS:
        raise LightingRigError(f"preset must be one of {tuple(LIGHTING_PRESETS)}, got {preset!r}")
    tgt = _vec3("target", target)
    tgt = (tgt[0], tgt[1], tgt[2])
    scale_f = _positive("scale", scale)
    rot = _finite("rotation_deg", rotation_deg)
    energy_f = _non_negative("energy_scale", energy_scale)
    if isinstance(extra_lights, (str, bytes)) or not isinstance(extra_lights, Sequence):
        raise LightingRigError("extra_lights must be a sequence")

    spec = LIGHTING_PRESETS[preset]
    lights: list[LightSpec] = []
    for entry in spec["lights"]:
        loc = _spherical_location(
            tgt,
            entry["azimuth_deg"] + rot,
            entry["elevation_deg"],
            entry["distance"] * scale_f,
        )
        lights.append(
            LightSpec(
                name=entry["name"],
                role=entry["role"],
                light_type=entry["light_type"],
                energy=entry["energy"] * energy_f,
                color=entry["color"],
                location=loc,
                rotation_euler=_look_at_euler(loc, tgt),
                size=entry["size"] * scale_f,
                cast_shadow=entry["cast_shadow"],
            )
        )
    for i, item in enumerate(extra_lights):
        lights.append(_coerce_light(i, item, tgt))

    return LightingRig(
        rig_id=preset if rig_id is None else rig_id,
        preset=preset,
        lights=tuple(lights),
        world_color=spec["world_color"],
        world_strength=spec["world_strength"] * energy_f,
        target=tgt,
    )


# --------------------------------------------------------------------------- #
# Blender script export
# --------------------------------------------------------------------------- #
_SCRIPT_BODY = '''

def _remove_existing(collection_name):
    existing = bpy.data.collections.get(collection_name)
    if existing is None:
        return
    for obj in list(existing.objects):
        data = obj.data
        bpy.data.objects.remove(obj, do_unlink=True)
        if isinstance(data, bpy.types.Light) and data.users == 0:
            bpy.data.lights.remove(data)
    bpy.data.collections.remove(existing)


def _ensure_world(scene):
    if scene.world is None:
        scene.world = bpy.data.worlds.new("animepipe_lighting_world")
    world = scene.world
    world.use_nodes = True
    background = world.node_tree.nodes.get("Background")
    if background is not None:
        background.inputs["Color"].default_value = tuple(RIG["world_color"]) + (1.0,)
        background.inputs["Strength"].default_value = RIG["world_strength"]
    return world


def build_rig(scene=None):
    scene = scene or bpy.context.scene
    collection_name = COLLECTION_PREFIX + RIG["rig_id"]
    _remove_existing(collection_name)
    collection = bpy.data.collections.new(collection_name)
    scene.collection.children.link(collection)
    created = []
    for spec in RIG["lights"]:
        light_name = collection_name + "_" + spec["name"]
        light_data = bpy.data.lights.new(name=light_name, type=spec["light_type"])
        light_data.energy = spec["energy"]
        light_data.color = tuple(spec["color"])
        light_data.use_shadow = spec["cast_shadow"]
        if spec["light_type"] == "AREA":
            light_data.shape = "SQUARE"
            light_data.size = spec["size"]
        elif spec["light_type"] == "SUN":
            light_data.angle = math.radians(spec["size"])
        else:
            light_data.shadow_soft_size = spec["size"]
        obj = bpy.data.objects.new(name=light_name, object_data=light_data)
        obj.location = tuple(spec["location"])
        obj.rotation_mode = "XYZ"
        obj.rotation_euler = tuple(spec["rotation_euler"])
        collection.objects.link(obj)
        created.append(obj.name)
    _ensure_world(scene)
    return created


if __name__ == "__main__":
    build_rig()
'''


def export_blender_lighting_script(rig: LightingRig, *, allow_paid: bool = False) -> str:
    """Return a deterministic Blender Python script that builds rig in the active scene.

    The script is plain Python (verified with ast.parse), imports bpy only when
    Blender runs it, contains no absolute paths, removes and rebuilds its own
    lighting collection (idempotent re-runs) and sets the world background colour
    and strength. It never saves the .blend file.
    """
    _check_paid(allow_paid)
    if not isinstance(rig, LightingRig):
        raise LightingRigError("rig must be a LightingRig")
    header = [
        '"""Generated by animepipe.blueprint_3d.lighting_rig. Do not edit by hand.',
        "",
        f"{_SCRIPT_MARKER} rig_id={rig.rig_id} preset={rig.preset}",
        '"""',
        "",
        "import math",
        "",
        "import bpy",
        "",
        "RIG = " + pprint.pformat(rig.to_dict(), sort_dicts=True, width=88),
        "COLLECTION_PREFIX = " + json.dumps(_COLLECTION_PREFIX),
    ]
    text = "\n".join(header) + "\n" + _SCRIPT_BODY
    ast.parse(text)
    return text
