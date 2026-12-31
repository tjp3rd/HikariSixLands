"""Shape list and shape-to-backend-value mapping for mouth-set rendering.

The shape vocabulary is the three basic PuppetRoute shapes (closed, half,
open) plus the Rhubarb codes A-H and X. The built-in mapping holds the
proposed starting values from the mouth-set research table (mouth-set research note
section 5). Those values are starting points to tune in the look test, not
final art direction.

A mapping file is a JSON object::

    {
      "schema_version": 1,
      "shapes": {
        "A": {
          "basic_shape": "closed",
          "cc4_rlpy": {"viseme": "M_B_P", "sliders": {"Mouth_Close": 1.0}},
          "blender_headless": {"shape_keys": {"Mouth_Close": 1.0}}
        },
        ...
      }
    }

Optional top-level ``cameras`` (angle -> camera object name) and
``mic_object`` (microphone object name) are Blender scene hints used by the
blender_headless backend; other backends ignore them.

Every one of the 12 shapes must be present. Backend value objects may hold only
the keys listed in BACKEND_VALUE_KEYS; slider and shape-key weights are finite
numbers from 0 to 1. The file is read with the strict, bounded JSON reader used
by the lip sync data formats (regular files only, size cap, duplicate keys and
non-finite numbers rejected).
"""

from __future__ import annotations

import copy
import hashlib
import math
import re
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType
from typing import Any

from animepipe.lipsync._json_io import (
    LipsyncDataError,
    choice,
    document,
    obj,
    read_json,
    string,
)

BASIC_SHAPES: tuple[str, ...] = ("closed", "half", "open")
RHUBARB_SHAPES: tuple[str, ...] = ("A", "B", "C", "D", "E", "F", "G", "H", "X")
SHAPES: tuple[str, ...] = BASIC_SHAPES + RHUBARB_SHAPES

MAPPING_BACKENDS: tuple[str, ...] = ("cc4_rlpy", "blender_headless")
MAPPING_ANGLES: tuple[str, ...] = ("front", "three_quarter", "profile")
MAPPING_OPTIONAL: tuple[str, ...] = ("cameras", "mic_object")
BACKEND_VALUE_KEYS: dict[str, tuple[str, ...]] = {
    "cc4_rlpy": ("viseme", "sliders"),
    "blender_headless": ("shape_keys",),
}
_WEIGHT_KEYS = ("sliders", "shape_keys")

_SHA_RE = re.compile(r"^[0-9a-f]{64}(?![\s\S])")


class MappingError(ValueError):
    """A shape mapping file is unreadable or invalid."""


def _freeze(value: Any) -> Any:
    if isinstance(value, Mapping):
        return MappingProxyType({k: _freeze(v) for k, v in value.items()})
    if isinstance(value, (list, tuple)):
        return tuple(_freeze(v) for v in value)
    return value


def _thaw(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {k: _thaw(v) for k, v in value.items()}
    if isinstance(value, tuple):
        return [_thaw(v) for v in value]
    return value


@dataclass(frozen=True)
class ShapeMapping:
    """Validated mapping; shapes maps each shape to its entry (read-only)."""

    shapes: Mapping[str, Mapping[str, Any]]
    source: str
    sha256: str | None = None
    cameras: Mapping[str, str] = MappingProxyType({})
    mic_object: str | None = None

    def backend_values(self, shape: str, backend: str) -> dict[str, Any]:
        """Return a plain-dict copy of the backend values for one shape."""
        if shape not in self.shapes:
            raise MappingError(f"unknown shape {shape!r}")
        if backend not in MAPPING_BACKENDS:
            raise MappingError(f"unknown backend {backend!r}")
        return _thaw(self.shapes[shape][backend])

    def basic_shape(self, shape: str) -> str:
        if shape not in self.shapes:
            raise MappingError(f"unknown shape {shape!r}")
        return str(self.shapes[shape]["basic_shape"])

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {"schema_version": 1, "shapes": _thaw(self.shapes)}
        if self.cameras:
            out["cameras"] = dict(self.cameras)
        if self.mic_object is not None:
            out["mic_object"] = self.mic_object
        return out


def _weights(value: Any, where: str) -> dict[str, float]:
    if not isinstance(value, Mapping):
        raise MappingError(f"{where}: expected an object of name -> weight")
    out: dict[str, float] = {}
    for name, weight in value.items():
        label = string(name, f"{where} key")
        if isinstance(weight, bool) or not isinstance(weight, (int, float)):
            raise MappingError(f"{where}.{label}: expected a number, got {weight!r}")
        number = float(weight)
        if not math.isfinite(number) or not 0.0 <= number <= 1.0:
            raise MappingError(f"{where}.{label}: weight must be within [0, 1], got {weight!r}")
        out[label] = number
    return {k: out[k] for k in sorted(out)}


def _backend_values(value: Any, backend: str, where: str, *, shape: str = "") -> dict[str, Any]:
    allowed = BACKEND_VALUE_KEYS[backend]
    data = obj(value, where, (), allowed)
    out: dict[str, Any] = {}
    for key in allowed:
        if key not in data:
            continue
        if key in _WEIGHT_KEYS:
            out[key] = _weights(data[key], f"{where}.{key}")
        else:
            text = string(data[key], f"{where}.{key}")
            if not text.strip():
                raise MappingError(f"{where}.{key}: expected a non-blank string")
            out[key] = text
    if backend == "cc4_rlpy":
        viseme = out.get("viseme")
        if viseme == "neutral" and shape not in ("closed", "X"):
            raise MappingError(
                f"{where}.viseme: 'neutral' is only valid for shapes 'closed' and 'X'"
            )
        sliders = out.get("sliders", {})
        if shape and shape not in ("closed", "X") and not sliders:
            raise MappingError(
                f"{where}.sliders: non-neutral shape {shape!r} requires at least one mouth slider"
            )
    return out


def parse_mapping(value: Any, *, source: str = "<mapping>", sha256: str | None = None) -> ShapeMapping:
    """Validate a decoded mapping document."""
    try:
        data = document(value, source, ("shapes",), MAPPING_OPTIONAL)
        shapes_raw = obj(data["shapes"], f"{source}.shapes", SHAPES)
        shapes: dict[str, Any] = {}
        for shape in SHAPES:
            where = f"{source}.shapes.{shape}"
            entry = obj(shapes_raw[shape], where, ("basic_shape", *MAPPING_BACKENDS))
            basic = choice(entry["basic_shape"], f"{where}.basic_shape", BASIC_SHAPES)
            shapes[shape] = {
                "basic_shape": basic,
                **{b: _backend_values(entry[b], b, f"{where}.{b}", shape=shape) for b in MAPPING_BACKENDS},
            }
        cameras: dict[str, str] = {}
        if "cameras" in data:
            raw = obj(data["cameras"], f"{source}.cameras", (), MAPPING_ANGLES)
            for angle, cam in raw.items():
                if angle not in MAPPING_ANGLES:
                    raise LipsyncDataError(
                        f"{source}.cameras: unknown angle {angle!r}; expected one of "
                        + ", ".join(MAPPING_ANGLES)
                    )
                cam_name = string(cam, f"{source}.cameras.{angle}")
                if not cam_name.strip():
                    raise MappingError(f"{source}.cameras.{angle}: camera name must not be blank")
                cameras[angle] = cam_name
        mic = None
        if "mic_object" in data:
            mic = string(data["mic_object"], f"{source}.mic_object")
            if not mic.strip():
                raise MappingError(f"{source}.mic_object: mic_object must not be blank")
    except LipsyncDataError as exc:
        raise MappingError(str(exc)) from exc
    return ShapeMapping(
        shapes=_freeze(shapes),
        source=source,
        sha256=sha256,
        cameras=MappingProxyType(dict(sorted(cameras.items()))),
        mic_object=mic,
    )


def file_sha256(path: str | Path) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def load_mapping(path: str | Path | None = None, *, expected_sha256: str | None = None) -> ShapeMapping:
    """Load a mapping file, or the built-in starting values when path is None.

    expected_sha256 (mouth_job mapping_file.sha256) must match the file.
    """
    if path is None:
        if expected_sha256 is not None:
            raise MappingError("expected_sha256 given but no mapping file")
        return parse_mapping(copy.deepcopy(DEFAULT_MAPPING), source="<built-in>")
    source = Path(path)
    try:
        data = read_json(source)
    except LipsyncDataError as exc:
        raise MappingError(str(exc)) from exc
    digest = file_sha256(source)
    if expected_sha256 is not None:
        if not isinstance(expected_sha256, str) or not _SHA_RE.fullmatch(expected_sha256):
            raise MappingError(f"expected_sha256: invalid sha256 {expected_sha256!r}")
        if digest != expected_sha256:
            raise MappingError(
                f"{source.name}: sha256 mismatch: expected {expected_sha256}, got {digest}"
            )
    return parse_mapping(data, source=source.name, sha256=digest)


def _entry(basic: str, viseme: str, sliders: dict[str, float]) -> dict[str, Any]:
    return {
        "basic_shape": basic,
        "cc4_rlpy": {"viseme": viseme, "sliders": dict(sliders)},
        # Blender shape keys come from the CC4 export (skinned expressions
        # converted to morphs); the exported key names are unverified, so the
        # starting values reuse the CC4 slider names.
        "blender_headless": {"shape_keys": dict(sliders)},
    }


_X = _entry("closed", "neutral", {})
_A = _entry("closed", "M_B_P", {"Mouth_Close": 1.0, "Mouth_Press_L": 1.0, "Mouth_Press_R": 1.0})
_C = _entry("half", "AE", {"Jaw_Open": 0.5})
_D = _entry("open", "Ah", {"Jaw_Open": 1.0, "V_Open": 1.0})

DEFAULT_MAPPING: dict[str, Any] = {
    "schema_version": 1,
    "shapes": {
        # The basic closed shape uses the relaxed idle mouth (X); A is the
        # pressed M/B/P mouth. Whether closed may reuse A is a QC decision.
        "closed": copy.deepcopy(_X),
        "half": copy.deepcopy(_C),
        "open": copy.deepcopy(_D),
        "A": _A,
        "B": _entry("half", "EE", {"Mouth_Stretch_L": 0.6, "Mouth_Stretch_R": 0.6, "Jaw_Open": 0.2}),
        "C": copy.deepcopy(_C),
        "D": copy.deepcopy(_D),
        "E": _entry("half", "Oh", {"Mouth_Funnel": 0.6}),
        "F": _entry("half", "W_OO", {"Mouth_Pucker": 0.8}),
        "G": _entry("half", "F_V", {"Mouth_Roll_In_Lower": 0.7}),
        "H": _entry("half", "T_L_D_N", {"Jaw_Open": 0.5}),
        "X": copy.deepcopy(_X),
    },
}
