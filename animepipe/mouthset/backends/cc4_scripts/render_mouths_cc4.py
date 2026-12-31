"""Attended Character Creator 4 plugin that renders raw mouth-shape PNGs.

UNVERIFIED: every RLPy API name, signature and behavior used here is UNVERIFIED
inside Character Creator 4. The names come from iClone 8 / CC4 research notes.
Test this script on the laptop with a placeholder character before relying on it.
All RLPy calls are isolated in RLPyAdapter; tests replace that module or adapter.

This file is standalone (standard library only, Python 3.8+) so it can be copied
into an attended job folder. Importing it does not run a job. It never exports
the character, launches an application, or uses the network.
"""

from __future__ import annotations

import hashlib
import importlib
import json
import math
import os
import re
import shutil
import stat
import struct
import tempfile
import zlib
from pathlib import Path

SHAPES = ("closed", "half", "open", "A", "B", "C", "D", "E", "F", "G", "H", "X")
ANGLES = ("front", "three_quarter", "profile")
TIERS = ("iContent", "Standard", "Enterprise", "own_made", "unknown")
RECEIPT_NAME = "cc4_receipt.json"
MAX_JSON_BYTES = 4 * 1024 * 1024
MAX_IMAGE_BYTES = 128 * 1024 * 1024
ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]*")
SHA_RE = re.compile(r"[0-9a-f]{64}")
WINDOWS_RESERVED = frozenset(
    ["CON", "PRN", "AUX", "NUL"]
    + ["COM%d" % i for i in range(1, 10)]
    + ["LPT%d" % i for i in range(1, 10)]
)

# Must stay byte-for-byte identical to animepipe.mouthset.mapping.DEFAULT_MAPPING
# (locked by tests/test_mvm_w1_fixround_mapping.py).
_DEFAULT = {
    "closed": ({}, {}),
    "half": ({"Jaw_Open": 0.5}, {"AE": 1.0}),
    "open": ({"Jaw_Open": 1.0, "V_Open": 1.0}, {"Ah": 1.0}),
    "A": ({"Mouth_Close": 1.0, "Mouth_Press_L": 1.0, "Mouth_Press_R": 1.0}, {"M_B_P": 1.0}),
    "B": ({"Mouth_Stretch_L": 0.6, "Mouth_Stretch_R": 0.6, "Jaw_Open": 0.2}, {"EE": 1.0}),
    "C": ({"Jaw_Open": 0.5}, {"AE": 1.0}),
    "D": ({"Jaw_Open": 1.0, "V_Open": 1.0}, {"Ah": 1.0}),
    "E": ({"Mouth_Funnel": 0.6}, {"Oh": 1.0}),
    "F": ({"Mouth_Pucker": 0.8}, {"W_OO": 1.0}),
    "G": ({"Mouth_Roll_In_Lower": 0.7}, {"F_V": 1.0}),
    "H": ({"Jaw_Open": 0.5}, {"T_L_D_N": 1.0}),
    "X": ({}, {}),
}
VISEME_ALIASES = {
    "M_B_P": ("M_B_P", "B_M_P"),
    "B_M_P": ("B_M_P", "M_B_P"),
}
DIRECT_VISEMES = frozenset(
    (
        "EE", "Er", "Eh", "Ih", "Ah", "Oh", "W_OO", "S_Z", "Ch_J", "F_V",
        "Th", "T_L_D_N", "M_B_P", "B_M_P", "K_G_H_NG", "AE", "R",
    )
)


class CC4Error(ValueError):
    """An attended CC4 job, mapping or result is invalid."""


_BASIC = {
    "closed": "closed", "half": "half", "open": "open",
    "A": "closed", "B": "half", "C": "half", "D": "open",
    "E": "half", "F": "half", "G": "half", "H": "half", "X": "closed",
}


def default_mapping():
    # The shared mapping format owned by animepipe/mouthset/mapping.py.
    shapes = {}
    for shape, (expr, vis) in _DEFAULT.items():
        values = {"viseme": next(iter(vis)) if vis else "neutral", "sliders": dict(expr)}
        shapes[shape] = {
            "basic_shape": _BASIC[shape],
            "cc4_rlpy": values,
            "blender_headless": {"shape_keys": dict(expr)},
        }
    return {"schema_version": 1, "shapes": shapes}


def _shared_to_cc4(mapping):
    """Validate the shared per-shape mapping (matching animepipe.mouthset.mapping.load_mapping)
    and translate it into the CC4 control form."""
    if not {"schema_version", "shapes"} <= set(mapping) or set(mapping) - {
        "schema_version", "shapes", "cameras", "mic_object"
    }:
        raise CC4Error(
            "mapping: shared format requires schema_version and shapes "
            "(optional cameras, mic_object)"
        )
    if type(mapping.get("schema_version")) is not int or mapping["schema_version"] != 1:
        raise CC4Error("mapping.schema_version: expected 1")
    if "cameras" in mapping:
        cameras = mapping["cameras"]
        if not isinstance(cameras, dict):
            raise CC4Error("mapping.cameras: expected an object")
        for angle, cam in cameras.items():
            if angle not in ANGLES:
                raise CC4Error("mapping.cameras: unknown angle %r" % (angle,))
            if not nonblank(cam):
                raise CC4Error("mapping.cameras.%s: expected a non-blank camera name" % angle)
    if "mic_object" in mapping and not nonblank(mapping["mic_object"]):
        raise CC4Error("mapping.mic_object: expected a non-blank string")
    shapes = mapping["shapes"]
    if not isinstance(shapes, dict):
        raise CC4Error("mapping.shapes: expected an object")
    missing_all = [s for s in SHAPES if s not in shapes]
    if missing_all:
        raise CC4Error("mapping.shapes: missing shape(s): %s" % ", ".join(missing_all))
    unknown_all = [s for s in shapes if s not in SHAPES]
    if unknown_all:
        raise CC4Error("mapping.shapes: unknown shape(s): %s" % ", ".join(sorted(map(str, unknown_all))))
    converted = {}
    for shape in SHAPES:
        entry = shapes[shape]
        where = "mapping.shapes.%s" % shape
        if not isinstance(entry, dict):
            raise CC4Error("%s: expected an object" % where)
        required_keys = {"basic_shape", "cc4_rlpy", "blender_headless"}
        if set(entry) != required_keys:
            missing_k = sorted(required_keys - set(entry))
            extra_k = sorted(set(entry) - required_keys)
            if missing_k:
                raise CC4Error("%s: missing field(s): %s" % (where, ", ".join(missing_k)))
            raise CC4Error("%s: unknown field(s): %s" % (where, ", ".join(extra_k)))
        if entry["basic_shape"] not in ("closed", "half", "open"):
            raise CC4Error("%s.basic_shape: invalid basic shape" % where)
        bh = entry["blender_headless"]
        if not isinstance(bh, dict):
            raise CC4Error("%s.blender_headless: expected an object" % where)
        bh_extra = set(bh) - {"shape_keys", "bone_poses", "armature"}
        if bh_extra:
            raise CC4Error("%s.blender_headless: unknown field(s): %s" % (where, ", ".join(sorted(bh_extra))))
        for wk in ("shape_keys", "bone_poses"):
            if wk in bh:
                _weights(bh[wk], "%s.blender_headless.%s" % (where, wk))
        if "armature" in bh and not nonblank(bh["armature"]):
            raise CC4Error("%s.blender_headless.armature: expected a non-blank string" % where)
        values = entry["cc4_rlpy"]
        if not isinstance(values, dict):
            raise CC4Error("%s.cc4_rlpy: expected an object" % where)
        extra = set(values) - {"viseme", "sliders"}
        if extra:
            raise CC4Error(
                "%s.cc4_rlpy: unknown field(s): %s" % (where, ", ".join(sorted(extra)))
            )
        sliders = values.get("sliders", {})
        viseme = values.get("viseme")
        visemes = {}
        if "viseme" in values:
            if not nonblank(viseme):
                raise CC4Error("%s.cc4_rlpy.viseme: expected a name" % where)
            if viseme != "neutral":
                visemes = {viseme: 1.0}
            elif shape not in ("closed", "X"):
                raise CC4Error("%s.cc4_rlpy.viseme: neutral is only valid for closed and X" % where)
        converted[shape] = {"expressions": sliders, "visemes": visemes}
    return {"schema_version": mapping["schema_version"], "cc4_rlpy": converted}


def sha256(data):
    return hashlib.sha256(data).hexdigest()


def dump(value):
    try:
        return (
            json.dumps(
                value, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False
            )
            + "\n"
        ).encode("utf-8")
    except (TypeError, ValueError, UnicodeError) as exc:
        raise CC4Error("cannot encode JSON: %s" % exc) from exc


def parse(data, name):
    def pairs(items):
        result = {}
        for key, value in items:
            if key in result:
                raise CC4Error("%s: duplicate JSON key %r" % (name, key))
            result[key] = value
        return result

    def bad_constant(value):
        raise CC4Error("%s: non-finite JSON number %s" % (name, value))

    def floating(value):
        number = float(value)
        if not math.isfinite(number):
            bad_constant(value)
        return number

    try:
        return json.loads(
            data.decode("utf-8"),
            object_pairs_hook=pairs,
            parse_constant=bad_constant,
            parse_float=floating,
        )
    except CC4Error:
        raise
    except (UnicodeError, ValueError, RecursionError) as exc:
        raise CC4Error("%s: invalid JSON: %s" % (name, exc)) from exc


def exists(path):
    return os.path.lexists(str(path))


def _open_regular(path):
    path = Path(path)
    try:
        info = path.lstat()
        if not stat.S_ISREG(info.st_mode):
            raise CC4Error("%s: expected a regular file, not a link or special file" % path.name)
        flags = os.O_RDONLY
        for flag in ("O_BINARY", "O_NOFOLLOW", "O_NONBLOCK"):
            flags |= getattr(os, flag, 0)
        fd = os.open(str(path), flags)
        try:
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                raise CC4Error("%s: expected a regular file" % path.name)
            return os.fdopen(fd, "rb")
        except BaseException:
            os.close(fd)
            raise
    except (OSError, ValueError) as exc:
        if isinstance(exc, CC4Error):
            raise
        raise CC4Error("%s: cannot read file: %s" % (path.name, exc)) from exc


def read_bytes(path, limit=MAX_JSON_BYTES):
    with _open_regular(path) as stream:
        try:
            data = stream.read(limit + 1)
        except OSError as exc:
            raise CC4Error("%s: cannot read file: %s" % (Path(path).name, exc)) from exc
    if len(data) > limit:
        raise CC4Error("%s: file exceeds %d bytes" % (Path(path).name, limit))
    return data


def read_doc(path):
    data = read_bytes(path)
    return parse(data, Path(path).name), data


def file_hash(path, destination=None):
    digest = hashlib.sha256()
    out = None
    try:
        with _open_regular(path) as stream:
            if destination is not None:
                out = open(str(destination), "wb")
            while True:
                chunk = stream.read(1024 * 1024)
                if not chunk:
                    break
                digest.update(chunk)
                if out is not None:
                    out.write(chunk)
    except OSError as exc:
        raise CC4Error("%s: cannot read or copy file: %s" % (Path(path).name, exc)) from exc
    finally:
        if out is not None:
            out.close()
    return digest.hexdigest()


def check_dir(path):
    path = Path(path)
    if exists(path):
        info = path.lstat()
        if not stat.S_ISDIR(info.st_mode):
            raise CC4Error("%s: expected a directory, not a link or file" % path.name)


def safe_child(root, relative):
    """Resolve a slash-separated relative path without following child links."""
    if not isinstance(relative, str) or not relative:
        raise CC4Error("expected a relative path")
    parts = relative.split("/")
    if any(
        p in ("", ".", "..") or "\\" in p or ":" in p or any(ord(c) < 32 for c in p)
        for p in parts
    ):
        raise CC4Error("unsafe relative path: %r" % relative)
    current = Path(root)
    check_dir(current)
    for index, part in enumerate(parts):
        current = current / part
        if current.is_symlink():
            raise CC4Error("symbolic links are not allowed: %s" % relative)
        if index < len(parts) - 1:
            check_dir(current)
    return current


def write_atomic(path, data):
    path = Path(path)
    if path.is_symlink():
        raise CC4Error("%s: symbolic links are not allowed" % path.name)
    fd, temp = tempfile.mkstemp(prefix=".cc4-", dir=str(path.parent))
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temp, str(path))
    finally:
        if os.path.exists(temp):
            os.unlink(temp)


def require_id(value, where):
    if not isinstance(value, str) or not ID_RE.fullmatch(value):
        raise CC4Error("%s: invalid identifier %r" % (where, value))
    return value


def require_path_id(value, where):
    require_id(value, where)
    if value.endswith(".") or value.split(".")[0].upper() in WINDOWS_RESERVED:
        raise CC4Error("%s: identifier is not a valid Windows file name: %r" % (where, value))
    return value


def shape_name(shape):
    if shape not in SHAPES:
        raise CC4Error("unknown mouth shape: %r" % shape)
    if shape in ("closed", "half", "open"):
        return "mouth_%s.png" % shape
    return "mouth_rhubarb_%s.png" % shape


def output_dir_for(job):
    path = "cc4_results/mouths/%s/%s" % (job["character_id"], job["angle"])
    if job.get("mic_variant", False):
        path += "/mic"
    return path


PNG_SIGNATURE = bytes([137, 80, 78, 71, 13, 10, 26, 10])


def png_size(data, name):
    """Check an 8-bit RGBA PNG using only the standard library."""
    if not data.startswith(PNG_SIGNATURE):
        raise CC4Error("%s: not a PNG file" % name)
    pos = 8
    size = None
    seen_data = False
    ended = False
    while pos + 12 <= len(data):
        length = struct.unpack(">I", data[pos : pos + 4])[0]
        kind = data[pos + 4 : pos + 8]
        end = pos + 12 + length
        if end > len(data):
            raise CC4Error("%s: truncated PNG" % name)
        body = data[pos + 8 : pos + 8 + length]
        crc = struct.unpack(">I", data[pos + 8 + length : end])[0]
        if (zlib.crc32(kind + body) & 0xFFFFFFFF) != crc:
            raise CC4Error("%s: corrupt PNG chunk" % name)
        if size is None:
            if kind != b"IHDR" or length != 13:
                raise CC4Error("%s: missing PNG header" % name)
            width, height, depth, color = struct.unpack(">IIBB", body[:10])
            if depth != 8 or color != 6:
                raise CC4Error("%s: expected an 8-bit RGBA PNG" % name)
            if width < 1 or height < 1:
                raise CC4Error("%s: empty PNG dimensions" % name)
            size = (width, height)
        elif kind == b"IHDR":
            raise CC4Error("%s: duplicate PNG header" % name)
        if kind == b"IDAT":
            seen_data = True
        pos = end
        if kind == b"IEND":
            ended = True
            break
    if not ended or not seen_data or pos != len(data):
        raise CC4Error("%s: incomplete or invalid PNG" % name)
    return size


def check_image(data, job, name):
    size = png_size(data, name)
    expected = (job["resolution"]["width"], job["resolution"]["height"])
    if size != expected:
        raise CC4Error(
            "%s: expected resolution %dx%d, got %dx%d" % ((name,) + expected + size)
        )
    return size

def nonblank(value):
    return isinstance(value, str) and bool(value.strip())


def license_info(record):
    if not isinstance(record, dict):
        raise CC4Error("license_record: expected an object")
    if not nonblank(record.get("license_ref")):
        raise CC4Error("license_record: a rights record license_ref is required")
    if not nonblank(record.get("cc4_edition")):
        raise CC4Error("license_record: cc4_edition is required")
    items = record.get("items")
    if not isinstance(items, list):
        raise CC4Error("license_record: items must list every store item on the character")
    clean = []
    seen = set()
    for item in items:
        if not isinstance(item, dict):
            raise CC4Error("license_record: each item must be an object")
        item_id = require_id(item.get("item_id"), "license_record.item_id")
        tier = item.get("tier")
        if tier not in TIERS:
            raise CC4Error("license_record: invalid tier %r" % (tier,))
        if item_id in seen:
            raise CC4Error("license_record: duplicate item %s" % item_id)
        seen.add(item_id)
        clean.append({"item_id": item_id, "tier": tier})
    tiers = sorted(set(item["tier"] for item in clean))
    return {
        "cc4_edition": record["cc4_edition"],
        "license_ref": record["license_ref"],
        "items": clean,
        "tiers": tiers,
        "contains_icontent": "iContent" in tiers,
        "contains_unknown": "unknown" in tiers,
        "use": "render_inside_cc4_only",
    }


def _weights(value, where):
    if not isinstance(value, dict):
        raise CC4Error("%s: expected an object of control names and weights" % where)
    for name, weight in value.items():
        if (
            not nonblank(name)
            or name != name.strip()
            or any(ord(c) < 32 or ord(c) == 127 for c in name)
        ):
            raise CC4Error("%s: invalid control name %r" % (where, name))
        if (
            isinstance(weight, bool)
            or not isinstance(weight, (int, float))
            or not math.isfinite(weight)
            or weight < 0
            or weight > 1
        ):
            raise CC4Error("%s.%s: weight must be a finite number from 0 to 1" % (where, name))
    return dict(value)


def parse_mapping(mapping, shapes):
    """Validate a shared mapping; legacy top-level cc4_rlpy format is rejected."""
    if not isinstance(mapping, dict):
        raise CC4Error("mapping: expected a JSON object")
    if "shapes" not in mapping:
        raise CC4Error("mapping: expected shared format with 'shapes' (legacy cc4_rlpy format is not supported)")
    mapping = _shared_to_cc4(mapping)
    unknown = set(mapping) - {"schema_version", "cc4_rlpy"}
    if unknown:
        raise CC4Error("mapping: unknown field(s): %s" % ", ".join(sorted(unknown)))
    if type(mapping.get("schema_version")) is not int or mapping["schema_version"] != 1:
        raise CC4Error("mapping.schema_version: expected 1")
    section = mapping.get("cc4_rlpy")
    if not isinstance(section, dict):
        raise CC4Error("mapping: missing cc4_rlpy section")
    parsed = {}
    for shape, entry in section.items():
        if shape not in SHAPES:
            raise CC4Error("mapping: unknown shape %r" % shape)
        where = "mapping.cc4_rlpy.%s" % shape
        if not isinstance(entry, dict) or "expressions" not in entry:
            raise CC4Error("%s: expected an object with expressions" % where)
        extra = set(entry) - {"expressions", "visemes"}
        if extra:
            raise CC4Error("%s: unknown field(s): %s" % (where, ", ".join(sorted(extra))))
        expressions = _weights(entry["expressions"], where + ".expressions")
        visemes = _weights(entry.get("visemes", {}), where + ".visemes")
        if len(visemes) > 1:
            raise CC4Error("%s.visemes: at most one 1:1 viseme is allowed" % where)
        if shape not in ("closed", "X") and not expressions:
            raise CC4Error("%s.expressions: a non-neutral shape needs mouth sliders" % where)
        parsed[shape] = {"expressions": expressions, "visemes": visemes}
    missing = [shape for shape in shapes if shape not in parsed]
    if missing:
        raise CC4Error("mapping: missing shape(s): %s" % ", ".join(missing))
    return parsed


JOB_FIELDS = {
    "schema_version", "job_id", "character_id", "angle", "shapes", "backend",
    "resolution", "output_dir", "camera_id", "allow_fallback", "mic_variant",
    "character_ref", "license_record", "mapping_file", "camera", "lighting",
    "pose", "look", "patch_size",
}


def validate_job(job):
    if not isinstance(job, dict):
        raise CC4Error("mouth job: expected an object")
    extra = set(job) - JOB_FIELDS
    if extra:
        raise CC4Error("mouth job: unknown field(s): %s" % ", ".join(sorted(extra)))
    if type(job.get("schema_version")) is not int or job["schema_version"] != 1:
        raise CC4Error("mouth job.schema_version: expected 1")
    if job.get("backend") != "cc4_rlpy":
        raise CC4Error("mouth job.backend: expected cc4_rlpy")
    require_id(job.get("job_id"), "job_id")
    require_path_id(job.get("character_id"), "character_id")
    if job.get("angle") not in ANGLES:
        raise CC4Error("mouth job.angle: invalid angle")
    shapes = job.get("shapes")
    if (
        not isinstance(shapes, list)
        or not shapes
        or any(not isinstance(s, str) or s not in SHAPES for s in shapes)
        or len(set(shapes)) != len(shapes)
    ):
        raise CC4Error("mouth job.shapes: expected unique known mouth shapes")
    resolution = job.get("resolution")
    if (
        not isinstance(resolution, dict)
        or set(resolution) != {"width", "height"}
        or any(type(resolution[k]) is not int or resolution[k] < 1 for k in resolution)
    ):
        raise CC4Error("mouth job.resolution: expected positive integer width and height")
    if type(job.get("mic_variant", False)) is not bool:
        raise CC4Error("mouth job.mic_variant: expected a boolean")
    if job.get("output_dir") != output_dir_for(job):
        raise CC4Error("mouth job.output_dir: unexpected output directory")
    require_id(job.get("camera_id"), "camera_id")
    for key in ("character_ref", "mapping_file"):
        ref = job.get(key)
        if not isinstance(ref, dict):
            raise CC4Error("mouth job.%s: required for an attended CC4 run" % key)
        digest = ref.get("sha256")
        if not isinstance(digest, str) or not SHA_RE.fullmatch(digest):
            raise CC4Error("mouth job.%s.sha256: required" % key)
        path = ref.get("path")
        if not isinstance(path, str) or not path.startswith("cc4_inputs/"):
            raise CC4Error("mouth job.%s.path: expected a file in cc4_inputs/" % key)
    if job["character_ref"].get("kind") not in ("cc4_project", "cc4_character", "fbx"):
        raise CC4Error("mouth job.character_ref.kind: unsupported by cc4_rlpy")
    license_info(job.get("license_record"))
    return job


def _check_status(result, action):
    if result is False:
        raise CC4Error("RLPy failed: %s" % action)
    is_error = getattr(result, "IsError", None)
    if callable(is_error) and is_error():
        raise CC4Error("RLPy failed: %s" % action)
    return result


class RLPyAdapter:
    """Thin wrapper; the only place that calls RLPy. All calls are UNVERIFIED in CC4."""

    def __init__(self, module=None):
        if module is None:
            try:
                module = importlib.import_module("RLPy")
            except ImportError as exc:
                raise CC4Error(
                    "RLPy is unavailable; run this script manually inside Character Creator 4"
                ) from exc
        self.rl = module
        self.avatar = None
        self.face = None
        self.viseme = None
        self.time = None
        self._active_viseme = None

    def load_character(self, path, kind):
        rl = self.rl
        if kind == "cc4_project":
            _check_status(rl.RFileIO.LoadProject(str(path)), "load project")
        else:
            if list(rl.RScene.GetAvatars()):
                raise CC4Error(
                    "start from an empty scene before loading a character or FBX file"
                )
            _check_status(rl.RFileIO.LoadFile(str(path)), "load character")
        avatars = list(rl.RScene.GetAvatars())
        if len(avatars) != 1:
            raise CC4Error("expected exactly one avatar after loading, found %d" % len(avatars))
        self.avatar = avatars[0]
        self.face = self.avatar.GetFaceComponent()
        if not self.face:
            raise CC4Error("the loaded character has no face component")
        self.viseme = self.avatar.GetVisemeComponent()
        self.time = rl.RGlobal.GetTime()

    def expression_names(self):
        return [str(name) for name in self.face.GetExpressionNames("")]

    def viseme_names(self, candidates):
        if not self.viseme:
            return []
        return [
            name
            for name in candidates
            if hasattr(self.rl, "EVisemeID_" + name.upper())
        ]

    def select_camera(self, camera_id):
        scene = self.rl.RScene
        cameras = [
            obj
            for obj in scene.FindObjects(self.rl.EObjectType_Camera)
            if obj.GetName() == camera_id
        ]
        if len(cameras) != 1:
            raise CC4Error(
                "expected one saved camera named %r, found %d" % (camera_id, len(cameras))
            )
        _check_status(scene.SetCurrentCamera(cameras[0]), "select camera")

    def set_microphone(self, enabled):
        scene = self.rl.RScene
        mics = [
            obj
            for obj in scene.FindObjects(self.rl.EObjectType_Prop)
            if obj.GetName() == "microphone"
        ]
        if len(mics) > 1 or (enabled and not mics):
            raise CC4Error("expected one prop named 'microphone', found %d" % len(mics))
        for mic in mics:
            _check_status(mic.SetVisible(self.time, enabled), "set microphone visibility")

    def _write_viseme(self, name, weight):
        key = self.rl.RVisemeKey()
        key.SetID(getattr(self.rl, "EVisemeID_" + name.upper()))
        key.SetWeight(float(weight) * 100.0)
        key.SetTime(self.time)
        _check_status(self.viseme.AddVisemeKey(key), "set viseme")

    def apply(self, driver, controls, reset_names):
        face = self.face
        values = {name: 0.0 for name in sorted(reset_names)}
        if self._active_viseme is not None:
            self._write_viseme(self._active_viseme, 0.0)
            self._active_viseme = None
        if driver in ("expressions", "viseme_expressions"):
            values.update(controls)
        _check_status(face.BeginKeyEditing(), "begin expression editing")
        try:
            if values:
                names = sorted(values)
                result = face.AddExpressionKeys(
                    self.time,
                    names,
                    [float(values[name]) for name in names],
                    self.rl.RTime.FromValue(1),
                )
                _check_status(result, "set expressions")
        finally:
            _check_status(face.EndKeyEditing(), "end expression editing")
        if driver == "viseme_keys":
            for name, weight in controls.items():
                self._write_viseme(name, weight)
                self._active_viseme = name
        _check_status(self.rl.RGlobal.SetTime(self.time), "refresh current time")

    def render(self, path):
        _check_status(self.rl.RGlobal.RenderImage(str(path)), "render image")

    def software_version(self):
        # No verified version API; do not invent a version.
        return None


def _is_mouth_control(name):
    return name in DIRECT_VISEMES or name.startswith(("Mouth_", "Jaw_", "V_", "Tongue_"))


def resolve_controls(api, mapping, shapes):
    """Resolve every shape before rendering; a missing control fails the whole job."""
    available = set(api.expression_names())
    reset = set(name for name in available if _is_mouth_control(name))
    for entry in mapping.values():
        reset.update(name for name in entry["expressions"] if name in available)
        reset.update(name for name in entry["visemes"] if name in available)

    resolved = {}
    errors = []
    for shape in shapes:
        entry = mapping[shape]
        expressions = entry["expressions"]
        missing = sorted(name for name in expressions if name not in available)
        if not missing:
            resolved[shape] = ("expressions", dict(expressions))
            continue

        chosen = None
        fallback_missing = []
        if entry["visemes"]:
            viseme, weight = next(iter(entry["visemes"].items()))
            aliases = VISEME_ALIASES.get(viseme, (viseme,))
            direct = [name for name in aliases if name in available]
            if direct:
                chosen = ("viseme_expressions", {direct[0]: weight})
            else:
                keyed = list(api.viseme_names(list(aliases)))
                if keyed:
                    chosen = ("viseme_keys", {keyed[0]: weight})
            fallback_missing = list(aliases)
        if chosen is None:
            message = "shape %s: missing mouth slider(s): %s" % (shape, ", ".join(missing))
            if fallback_missing:
                message += "; missing fallback viseme(s): %s" % ", ".join(fallback_missing)
            else:
                message += "; no fallback viseme is mapped"
            errors.append(message)
        else:
            resolved[shape] = chosen
            if chosen[0] == "viseme_expressions":
                reset.update(chosen[1])
    if errors:
        raise CC4Error(
            "%s. Available expression sliders: %s"
            % ("; ".join(errors), ", ".join(sorted(available)) or "(none)")
        )
    return resolved, reset


def receipt_metadata(job, job_bytes):
    return {
        "schema_version": 1,
        "backend": "cc4_rlpy",
        "attended": True,
        "job_id": job["job_id"],
        "job_sha256": sha256(job_bytes),
        "character_id": job["character_id"],
        "character_sha256": job["character_ref"]["sha256"],
        "mapping_sha256": job["mapping_file"]["sha256"],
        "angle": job["angle"],
        "mic_variant": job.get("mic_variant", False),
        "camera_id": job["camera_id"],
        "scene_settings": {
            key: job[key] for key in ("camera", "lighting", "pose", "look") if key in job
        },
        "license": license_info(job["license_record"]),
        "api_status": "UNVERIFIED",
        "cost_usd": 0,
    }


def run_job(job_path, api=None):
    """Run one job from inside CC4 after a person starts the script.

    api optionally supplies an object with the same methods as RLPyAdapter.
    """
    job_path = Path(job_path)
    root = job_path.absolute().parent
    job, job_bytes = read_doc(job_path)
    validate_job(job)

    character = safe_child(root, job["character_ref"]["path"])
    if file_hash(character) != job["character_ref"]["sha256"]:
        raise CC4Error("character sha256 mismatch")
    mapping_path = safe_child(root, job["mapping_file"]["path"])
    mapping_doc, mapping_bytes = read_doc(mapping_path)
    if sha256(mapping_bytes) != job["mapping_file"]["sha256"]:
        raise CC4Error("mapping sha256 mismatch")
    mapping = parse_mapping(mapping_doc, job["shapes"])

    results = safe_child(root, "cc4_results")
    check_dir(results)
    target_dir = safe_child(root, job["output_dir"])
    check_dir(target_dir)
    if exists(results) and any(results.iterdir()):
        raise CC4Error(
            "cc4_results is not empty; move the previous results aside before running again"
        )

    if api is None:
        api = RLPyAdapter()
    staging = Path(tempfile.mkdtemp(prefix=".cc4-render-", dir=str(root)))
    created = []
    try:
        api.load_character(character, job["character_ref"]["kind"])
        resolved, reset = resolve_controls(api, mapping, job["shapes"])
        api.select_camera(job["camera_id"])
        api.set_microphone(job.get("mic_variant", False))

        files = []
        for shape in job["shapes"]:
            driver, controls = resolved[shape]
            api.apply(driver, controls, sorted(reset))
            filename = shape_name(shape)
            image_path = staging / filename
            api.render(image_path)
            data = read_bytes(image_path, MAX_IMAGE_BYTES)
            width, height = check_image(data, job, filename)
            files.append(
                {
                    "shape": shape,
                    "name": job["output_dir"][len("cc4_results/"):] + "/" + filename,
                    "sha256": sha256(data),
                    "width": width,
                    "height": height,
                    "mode": "RGBA",
                    "driver": driver,
                    "controls": controls,
                }
            )

        version = api.software_version()
        if version is not None and not nonblank(version):
            raise CC4Error("software version must be a non-empty string or None")
        receipt = receipt_metadata(job, job_bytes)
        receipt["software_version"] = version
        receipt["files"] = files

        target_dir.mkdir(parents=True, exist_ok=True)
        for entry in files:
            target = safe_child(results, entry["name"])
            if exists(target):
                raise CC4Error("refusing to overwrite %s" % entry["name"])
            os.replace(str(staging / shape_name(entry["shape"])), str(target))
            created.append(target)
        # The receipt is the completion marker and is always written last.
        write_atomic(safe_child(results, RECEIPT_NAME), dump(receipt))
        return receipt
    except BaseException as exc:
        for path in created:
            try:
                path.unlink()
            except OSError:
                pass
        if isinstance(exc, (CC4Error, KeyboardInterrupt, SystemExit)):
            raise
        if isinstance(exc, Exception):
            raise CC4Error("CC4 render failed: %s" % exc) from exc
        raise
    finally:
        shutil.rmtree(str(staging), ignore_errors=True)


def main():
    script = globals().get("__file__")
    if not script:
        raise CC4Error("cannot locate mouth_job.json; call run_job(path)")
    return run_job(Path(script).absolute().parent / "mouth_job.json")


def initialize_plugin():
    """CC4 calls this at plugin startup. Never render without a person starting it."""
    return None


if __name__ == "__main__":
    main()
