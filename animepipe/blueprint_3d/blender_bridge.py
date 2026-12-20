"""Deterministic Blender bridge for BlueprintRoute ControlPass rendering (stdlib only).

Generates a headless Blender (bpy) Python script from a validated
BlenderPassSpec, builds the headless command line that runs it, and dry-run
validates generated scripts with the ast module. Nothing in this module imports
bpy, launches Blender, or touches the filesystem, so importing and testing it
never requires a Blender installation.

Conventions follow animepipe.blueprint_3d.control_pass: shot ids match the
pattern of letters, digits, underscore, dot and dash; resolution accepts
(width, height) or "WIDTHxHEIGHT"; fps is a positive number; output paths are
portable POSIX paths of the form "<pass>/<shot_id>_<pass>_" (Blender appends
the frame number).

Frames are 1-based Blender frames: frame 1 through total_frames.
Camera keyframes are mappings with "frame" plus optional "location",
"rotation_euler" (radians), and "lens" (mm). Blocking proxies are mappings
with "name" plus optional "shape" (cube, sphere, cylinder, plane),
"location", "rotation_euler", and "scale".
"""

from __future__ import annotations

import ast
import json
import math
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

BRIDGE_PASSES: tuple[str, ...] = ("depth", "normal", "canny", "lineart")
PROXY_SHAPES: tuple[str, ...] = ("cube", "sphere", "cylinder", "plane")
STAGE = "blender_bridge"
SCRIPT_MARKER = "ANIMEPIPE_BLENDER_BRIDGE"
PASS_MARKER_PREFIX = "ANIMEPIPE_PASS:"
DEFAULT_LENS_MM = 50.0
DEFAULT_CAMERA_LOCATION: tuple[float, float, float] = (0.0, -10.0, 1.7)
DEFAULT_CAMERA_ROTATION: tuple[float, float, float] = (math.pi / 2.0, 0.0, 0.0)
WORKSPACE_TOKEN = "/workspace" "/"

_SHOT_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]*$")
_PROXY_NAME_RE = _SHOT_ID_RE
_RES_RE = re.compile(r"^(\d+)x(\d+)$")
_DRIVE_RE = re.compile(r"^[A-Za-z]:")
_CAMERA_KEYS = frozenset({"frame", "location", "rotation_euler", "lens"})
_PROXY_KEYS = frozenset({"name", "shape", "location", "rotation_euler", "scale"})


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _finite(name: str, value: Any) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{name} must be a number, got {value!r}")
    fvalue = float(value)
    if not math.isfinite(fvalue):
        raise ValueError(f"{name} must be finite, got {value!r}")
    return fvalue


def _vec3(name: str, value: Any, *, positive: bool = False) -> list[float]:
    if isinstance(value, (str, bytes)) or not isinstance(value, Sequence) or len(value) != 3:
        raise ValueError(f"{name} must be a sequence of 3 numbers")
    out = [_finite(f"{name}[{i}]", v) for i, v in enumerate(value)]
    if positive and any(v <= 0 for v in out):
        raise ValueError(f"{name} components must be > 0")
    return out


def _as_path_text(name: str, value: Any) -> str:
    if isinstance(value, Path):
        value = value.as_posix()
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{name} must be a non-empty path string")
    if "\x00" in value:
        raise ValueError(f"{name} must not contain NUL characters")
    return value


def _relative_posix(name: str, value: Any) -> str:
    text = _as_path_text(name, value).replace("\\", "/")
    if text.startswith("/") or _DRIVE_RE.match(text):
        raise ValueError(f"{name} must be a relative path, got {value!r}")
    if WORKSPACE_TOKEN in "/" + text:
        raise ValueError(f"{name} must not contain {WORKSPACE_TOKEN!r} paths")
    parts = [p for p in text.split("/") if p not in ("", ".")]
    if any(p == ".." for p in parts):
        raise ValueError(f"{name} must not contain '..' segments")
    if not parts:
        raise ValueError(f"{name} must name a directory")
    return "/".join(parts)


def _check_cli_path(name: str, value: Any) -> str:
    text = _as_path_text(name, value)
    if WORKSPACE_TOKEN in text.replace("\\", "/"):
        raise ValueError(f"{name} must not contain {WORKSPACE_TOKEN!r} paths")
    return Path(text).as_posix()


def _check_mapping_keys(label: str, item: Any, allowed: frozenset[str]) -> Mapping[str, Any]:
    if not isinstance(item, Mapping):
        raise ValueError(f"{label} must be a mapping")
    unknown = set(item) - allowed
    if unknown:
        raise ValueError(f"{label} has unknown keys: {sorted(map(str, unknown))}")
    return item


def _copy_entry(entry: Mapping[str, Any]) -> dict[str, Any]:
    return {k: (list(v) if isinstance(v, list) else v) for k, v in entry.items()}


@dataclass(frozen=True)
class BlenderPassSpec:
    """Validated description of one Blender ControlPass render job.

    passes is normalized to a tuple ordered as in BRIDGE_PASSES.
    resolution accepts (width, height) or "WIDTHxHEIGHT".
    camera_keyframes and blocking_proxies are normalized to tuples of plain
    dicts with fully populated finite values; keyframes are sorted by frame and
    proxies keep their input order. output_dir must be relative.
    """

    shot_id: str
    fps: float = 24.0
    total_frames: int = 1
    resolution: tuple[int, int] = (1920, 1080)
    passes: tuple[str, ...] = BRIDGE_PASSES
    camera_keyframes: tuple[Mapping[str, Any], ...] = ()
    blocking_proxies: tuple[Mapping[str, Any], ...] = ()
    output_dir: str = "control_passes"

    def __post_init__(self) -> None:
        put = object.__setattr__
        if not isinstance(self.shot_id, str) or not _SHOT_ID_RE.match(self.shot_id):
            raise ValueError("shot_id must match ^[A-Za-z0-9][A-Za-z0-9_.-]*$")

        fps = _finite("fps", self.fps)
        if fps <= 0:
            raise ValueError("fps must be a positive number")
        put(self, "fps", fps)

        if not _is_int(self.total_frames) or self.total_frames < 1:
            raise ValueError("total_frames must be an integer >= 1")

        res: Any = self.resolution
        if isinstance(res, str):
            m = _RES_RE.match(res)
            if not m:
                raise ValueError("resolution string must look like 'WIDTHxHEIGHT'")
            res = (int(m.group(1)), int(m.group(2)))
        if (
            isinstance(res, (str, bytes))
            or not isinstance(res, Sequence)
            or len(res) != 2
            or not all(_is_int(v) and v > 0 for v in res)
        ):
            raise ValueError("resolution must be (width, height) positive integers")
        put(self, "resolution", (int(res[0]), int(res[1])))

        passes = self.passes
        if isinstance(passes, (str, bytes)) or not isinstance(passes, Sequence) or not passes:
            raise ValueError("passes must be a non-empty sequence of pass types")
        seen: set[str] = set()
        for p in passes:
            if p not in BRIDGE_PASSES:
                raise ValueError(f"unknown pass type {p!r}; valid: {', '.join(BRIDGE_PASSES)}")
            if p in seen:
                raise ValueError(f"duplicate pass type {p!r}")
            seen.add(p)
        put(self, "passes", tuple(p for p in BRIDGE_PASSES if p in seen))

        put(self, "camera_keyframes", self._normalize_keyframes(self.camera_keyframes))
        put(self, "blocking_proxies", self._normalize_proxies(self.blocking_proxies))
        put(self, "output_dir", _relative_posix("output_dir", self.output_dir))

    def _normalize_keyframes(self, raw: Any) -> tuple[dict[str, Any], ...]:
        if isinstance(raw, (str, bytes)) or not isinstance(raw, Sequence):
            raise ValueError("camera_keyframes must be a sequence of mappings")
        out: list[dict[str, Any]] = []
        frames: set[int] = set()
        for i, item in enumerate(raw):
            label = f"camera_keyframes[{i}]"
            kf = _check_mapping_keys(label, item, _CAMERA_KEYS)
            if "frame" not in kf:
                raise ValueError(f"{label} requires 'frame'")
            frame = kf["frame"]
            if not _is_int(frame) or not 1 <= frame <= self.total_frames:
                raise ValueError(f"{label} frame must be an integer in [1, {self.total_frames}]")
            if frame in frames:
                raise ValueError(f"{label} duplicate frame {frame}")
            frames.add(frame)
            lens = _finite(f"{label} lens", kf.get("lens", DEFAULT_LENS_MM))
            if lens <= 0:
                raise ValueError(f"{label} lens must be > 0")
            out.append(
                {
                    "frame": int(frame),
                    "location": _vec3(f"{label} location", kf.get("location", DEFAULT_CAMERA_LOCATION)),
                    "rotation_euler": _vec3(
                        f"{label} rotation_euler", kf.get("rotation_euler", DEFAULT_CAMERA_ROTATION)
                    ),
                    "lens": lens,
                }
            )
        out.sort(key=lambda entry: entry["frame"])
        return tuple(out)

    def _normalize_proxies(self, raw: Any) -> tuple[dict[str, Any], ...]:
        if isinstance(raw, (str, bytes)) or not isinstance(raw, Sequence):
            raise ValueError("blocking_proxies must be a sequence of mappings")
        out: list[dict[str, Any]] = []
        names: set[str] = set()
        for i, item in enumerate(raw):
            label = f"blocking_proxies[{i}]"
            proxy = _check_mapping_keys(label, item, _PROXY_KEYS)
            name = proxy.get("name")
            if not isinstance(name, str) or not _PROXY_NAME_RE.match(name):
                raise ValueError(f"{label} name must match ^[A-Za-z0-9][A-Za-z0-9_.-]*$")
            if name in names:
                raise ValueError(f"{label} duplicate proxy name {name!r}")
            names.add(name)
            shape = proxy.get("shape", "cube")
            if shape not in PROXY_SHAPES:
                raise ValueError(f"{label} unknown shape {shape!r}; valid: {', '.join(PROXY_SHAPES)}")
            out.append(
                {
                    "name": name,
                    "shape": shape,
                    "location": _vec3(f"{label} location", proxy.get("location", (0.0, 0.0, 0.0))),
                    "rotation_euler": _vec3(
                        f"{label} rotation_euler", proxy.get("rotation_euler", (0.0, 0.0, 0.0))
                    ),
                    "scale": _vec3(f"{label} scale", proxy.get("scale", (1.0, 1.0, 1.0)), positive=True),
                }
            )
        return tuple(out)

    @property
    def frame_start(self) -> int:
        return 1

    @property
    def frame_end(self) -> int:
        return self.total_frames

    def output_prefix(self, pass_name: str) -> str:
        """Output-dir-relative Blender file prefix "<pass>/<shot_id>_<pass>_"."""
        if pass_name not in self.passes:
            raise ValueError(f"pass {pass_name!r} is not enabled in this spec")
        return f"{pass_name}/{self.shot_id}_{pass_name}_"

    def to_dict(self) -> dict[str, Any]:
        """Deterministic JSON-ready representation (relative paths only)."""
        return {
            "shot_id": self.shot_id,
            "fps": self.fps,
            "total_frames": self.total_frames,
            "frame_start": self.frame_start,
            "frame_end": self.frame_end,
            "resolution": list(self.resolution),
            "passes": list(self.passes),
            "camera_keyframes": [_copy_entry(kf) for kf in self.camera_keyframes],
            "blocking_proxies": [_copy_entry(px) for px in self.blocking_proxies],
            "output_dir": self.output_dir,
            "outputs": {p: self.output_prefix(p) for p in self.passes},
        }


_SCRIPT_BODY = '''

def _script_args():
    argv = sys.argv
    if "--" in argv:
        return argv[argv.index("--") + 1:]
    return []


def _resolve_base_dir():
    args = _script_args()
    if "--base-dir" in args:
        idx = args.index("--base-dir")
        if idx + 1 < len(args):
            return os.path.abspath(args[idx + 1])
    blend = bpy.data.filepath
    if blend:
        return os.path.dirname(os.path.abspath(blend))
    return os.getcwd()


def _setup_render(scene):
    scene.render.fps = int(round(float(SPEC["fps"])))
    scene.render.fps_base = float(scene.render.fps) / float(SPEC["fps"])
    width, height = SPEC["resolution"]
    scene.render.resolution_x = int(width)
    scene.render.resolution_y = int(height)
    scene.render.resolution_percentage = 100
    scene.frame_start = int(SPEC["frame_start"])
    scene.frame_end = int(SPEC["frame_end"])
    scene.render.image_settings.file_format = "PNG"
    scene.render.image_settings.color_mode = "RGB"
    scene.render.use_file_extension = True


def _setup_camera(scene):
    cam = bpy.data.objects.get(CAMERA_NAME)
    if cam is None or cam.type != "CAMERA":
        cam_data = bpy.data.cameras.new(CAMERA_NAME)
        cam = bpy.data.objects.new(CAMERA_NAME, cam_data)
        scene.collection.objects.link(cam)
    cam.animation_data_clear()
    cam.data.animation_data_clear()
    scene.camera = cam
    keyframes = SPEC["camera_keyframes"]
    if not keyframes:
        keyframes = [DEFAULT_CAMERA]
    for kf in keyframes:
        frame = int(kf["frame"])
        cam.location = tuple(kf["location"])
        cam.rotation_euler = tuple(kf["rotation_euler"])
        cam.data.lens = float(kf["lens"])
        cam.keyframe_insert(data_path="location", frame=frame)
        cam.keyframe_insert(data_path="rotation_euler", frame=frame)
        cam.data.keyframe_insert(data_path="lens", frame=frame)
    return cam


def _setup_proxies(scene):
    coll = bpy.data.collections.get(PROXY_COLLECTION)
    if coll is None:
        coll = bpy.data.collections.new(PROXY_COLLECTION)
    if coll.name not in [c.name for c in scene.collection.children]:
        scene.collection.children.link(coll)
    for obj in list(coll.objects):
        bpy.data.objects.remove(obj, do_unlink=True)
    adders = {
        "cube": lambda: bpy.ops.mesh.primitive_cube_add(size=1.0),
        "sphere": lambda: bpy.ops.mesh.primitive_uv_sphere_add(radius=0.5),
        "cylinder": lambda: bpy.ops.mesh.primitive_cylinder_add(radius=0.5, depth=1.0),
        "plane": lambda: bpy.ops.mesh.primitive_plane_add(size=1.0),
    }
    created = []
    for proxy in SPEC["blocking_proxies"]:
        adders[proxy["shape"]]()
        obj = bpy.context.active_object
        obj.name = "proxy_" + proxy["name"]
        for parent in list(obj.users_collection):
            parent.objects.unlink(obj)
        coll.objects.link(obj)
        obj.location = tuple(proxy["location"])
        obj.rotation_euler = tuple(proxy["rotation_euler"])
        obj.scale = tuple(proxy["scale"])
        created.append(obj)
    return created


def _compositor_nodes(scene):
    if hasattr(scene, "compositing_node_group"):
        group = bpy.data.node_groups.new(TREE_NAME, "CompositorNodeTree")
        scene.compositing_node_group = group
        return group
    scene.use_nodes = True
    return scene.node_tree


def _set_file_output(file_output, target_dir, slot):
    if hasattr(file_output, "file_slots"):
        file_output.base_path = target_dir
        file_output.file_slots[0].path = slot
    else:
        file_output.directory = target_dir
        file_output.file_name = slot
    file_output.format.file_format = "PNG"


def _setup_compositor(scene, base_dir):
    view_layer = bpy.context.view_layer
    passes = list(SPEC["passes"])
    if "depth" in passes:
        view_layer.use_pass_z = True
    if "normal" in passes:
        view_layer.use_pass_normal = True
    nodes = _compositor_nodes(scene)
    nodes.nodes.clear()
    render_layers = nodes.nodes.new("CompositorNodeRLayers")
    render_layers.location = (0, 0)
    output_root = os.path.join(base_dir, SPEC["output_dir"])
    y = 0
    for pass_name in passes:
        prefix = SPEC["outputs"][pass_name]
        file_output = nodes.nodes.new("CompositorNodeOutputFile")
        file_output.label = "ANIMEPIPE_PASS:" + pass_name
        file_output.location = (600, y)
        y -= 300
        target_dir = os.path.join(output_root, os.path.dirname(prefix))
        os.makedirs(target_dir, exist_ok=True)
        _set_file_output(file_output, target_dir, os.path.basename(prefix))
        if pass_name == "depth":
            normalize = nodes.nodes.new("CompositorNodeNormalize")
            normalize.location = (300, 0)
            nodes.links.new(render_layers.outputs["Depth"], normalize.inputs[0])
            nodes.links.new(normalize.outputs[0], file_output.inputs[0])
        elif pass_name == "normal":
            nodes.links.new(render_layers.outputs["Normal"], file_output.inputs[0])
        elif pass_name == "canny":
            sobel = nodes.nodes.new("CompositorNodeFilter")
            sobel.filter_type = "SOBEL"
            sobel.location = (300, -300)
            nodes.links.new(render_layers.outputs["Image"], sobel.inputs["Image"])
            nodes.links.new(sobel.outputs["Image"], file_output.inputs[0])
        elif pass_name == "lineart":
            laplace = nodes.nodes.new("CompositorNodeFilter")
            laplace.filter_type = "LAPLACE"
            laplace.location = (300, -600)
            nodes.links.new(render_layers.outputs["Image"], laplace.inputs["Image"])
            nodes.links.new(laplace.outputs["Image"], file_output.inputs[0])


def main():
    scene = bpy.context.scene
    base_dir = _resolve_base_dir()
    _setup_render(scene)
    _setup_camera(scene)
    _setup_proxies(scene)
    _setup_compositor(scene, base_dir)
    bpy.ops.render.render(animation=True)


main()
'''


def generate_blender_script(spec: BlenderPassSpec) -> str:
    """Return a deterministic headless Blender script for spec.

    The script is plain Python (verified with ast.parse) that imports bpy only
    when Blender runs it. Every path embedded in it is relative. At run time the
    output root is resolved against "--base-dir <dir>" (after Blender's "--"
    separator), else the directory of the opened .blend file, else the current
    working directory.
    """
    if not isinstance(spec, BlenderPassSpec):
        raise TypeError("spec must be a BlenderPassSpec")
    data = spec.to_dict()
    header = [
        '"""Generated by animepipe.blueprint_3d.blender_bridge. Do not edit by hand.',
        "",
        f"{SCRIPT_MARKER} shot_id={spec.shot_id}",
        *[f"{PASS_MARKER_PREFIX} {p}" for p in spec.passes],
        '"""',
        "",
        "import os",
        "import sys",
        "",
        "import bpy",
        "",
        "SPEC = " + json.dumps(data, indent=4, sort_keys=True),
        "CAMERA_NAME = " + json.dumps("animepipe_camera"),
        "PROXY_COLLECTION = " + json.dumps("animepipe_blocking_proxies"),
        "TREE_NAME = " + json.dumps("animepipe_control_passes"),
        "DEFAULT_CAMERA = "
        + json.dumps(
            {
                "frame": 1,
                "location": list(DEFAULT_CAMERA_LOCATION),
                "rotation_euler": list(DEFAULT_CAMERA_ROTATION),
                "lens": DEFAULT_LENS_MM,
            },
            sort_keys=True,
        ),
    ]
    text = "\n".join(header) + "\n" + _SCRIPT_BODY
    ast.parse(text)
    return text


def build_blender_command(
    script_path: str | Path,
    *,
    blender_bin: str = "blender",
    blend_file: str | Path | None = None,
) -> list[str]:
    """Headless Blender argv that runs script_path (never executed here).

    Returns [blender_bin, "--background", <blend_file>?, "--python", script_path].
    Paths containing machine-local workspace prefixes are rejected so commands stay portable.
    """
    script = _check_cli_path("script_path", script_path)
    if not isinstance(blender_bin, str) or not blender_bin.strip():
        raise ValueError("blender_bin must be a non-empty string")
    cmd = [blender_bin, "--background"]
    if blend_file is not None:
        blend = _check_cli_path("blend_file", blend_file)
        if Path(blend).suffix.lower() != ".blend":
            raise ValueError("blend_file must point to a .blend file")
        cmd.append(blend)
    cmd.extend(["--python", script])
    return cmd


def validate_blender_script(script_text: str) -> list[str]:
    """Dry-run validate a generated Blender script; return problems (empty list = valid).

    Checks that the text is a string of valid Python syntax, imports bpy,
    carries the bridge marker and at least one known "ANIMEPIPE_PASS:" marker
    (and no unknown pass markers), and contains no hardcoded machine-local workspace
    paths and no absolute file paths.
    """
    if not isinstance(script_text, str):
        return ["script_text must be a string"]
    try:
        tree = ast.parse(script_text)
    except SyntaxError as exc:
        return [f"syntax error: {exc.msg} (line {exc.lineno})"]

    problems: list[str] = []
    imports_bpy = any(
        (isinstance(n, ast.Import) and any(a.name == "bpy" for a in n.names))
        or (isinstance(n, ast.ImportFrom) and n.module == "bpy")
        for n in ast.walk(tree)
    )
    if not imports_bpy:
        problems.append("script does not import bpy")

    if SCRIPT_MARKER not in script_text:
        problems.append(f"missing bridge marker {SCRIPT_MARKER}")

    marked = re.findall(re.escape(PASS_MARKER_PREFIX) + r"\s*([A-Za-z0-9_-]+)", script_text)
    if not marked:
        problems.append(f"missing required pass markers ({PASS_MARKER_PREFIX} <pass>)")
    for name in marked:
        if name not in BRIDGE_PASSES:
            problems.append(f"unknown pass marker {name!r}")

    for lineno, line in enumerate(script_text.splitlines(), start=1):
        if WORKSPACE_TOKEN in line.replace("\\", "/"):
            problems.append(f"hardcoded {WORKSPACE_TOKEN} path on line {lineno}")

    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            value = node.value.replace("\\", "/")
            if value.startswith("/") and WORKSPACE_TOKEN not in value:
                problems.append(f"absolute path {node.value!r} on line {node.lineno}")
            elif _DRIVE_RE.match(value) and "/" in value:
                problems.append(f"absolute path {node.value!r} on line {node.lineno}")
    return problems


__all__ = [
    "BRIDGE_PASSES",
    "DEFAULT_CAMERA_LOCATION",
    "DEFAULT_CAMERA_ROTATION",
    "DEFAULT_LENS_MM",
    "PASS_MARKER_PREFIX",
    "PROXY_SHAPES",
    "SCRIPT_MARKER",
    "STAGE",
    "WORKSPACE_TOKEN",
    "BlenderPassSpec",
    "build_blender_command",
    "generate_blender_script",
    "validate_blender_script",
]
