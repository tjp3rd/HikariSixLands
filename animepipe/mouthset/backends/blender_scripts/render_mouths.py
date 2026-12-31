"""Blender-side mouth-set renderer (runs inside Blender, stdlib only).

Invoked by animepipe.mouthset.backends.blender_headless as:
    blender -b -Y --python-exit-code 3 <template.blend> -P render_mouths.py -- <job.json>

The job file is JSON written by the backend:
    mode          "list" or "render"
    result_path   where this script writes its JSON result
    mapping       the shape -> shape-key mapping (render mode)
    shapes        requested shape names (render mode)
    angle         front | three_quarter | profile (render mode)
    resolution    [width, height] (render mode)
    mic_variant   bool (render mode)
    camera        optional mouth_job camera object (render mode)
    output_dir    directory for raw PNGs (render mode)

The script never saves the .blend. Every failure writes {"ok": false, "error": ...}
to result_path and exits with code 3, so the backend fails closed.
"""

import hashlib
import json
import math
import os
import struct
import sys
import tempfile
import zlib

import bpy

EXIT_FAILURE = 3
ANGLES = ("front", "three_quarter", "profile")
SHAPES = ("closed", "half", "open", "A", "B", "C", "D", "E", "F", "G", "H", "X")
PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
# Critical chunks plus colour-space chunks. Everything else (Blender's tEXt
# Date/RenderTime/File stamps, eXIf, pHYs, oFFs, ...) is dropped so the file
# bytes depend only on the pixels and carry no wall-clock or host path.
PNG_KEEP_CHUNKS = {b"IHDR", b"PLTE", b"IDAT", b"IEND", b"tRNS", b"sRGB", b"gAMA", b"cHRM", b"cICP", b"iCCP"}


class JobError(Exception):
    """A fail-closed condition in the job, template or mapping."""


def _sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for block in iter(lambda: fh.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def _write_json(path, payload):
    if os.path.islink(path):
        raise JobError("refusing to write JSON to symbolic link: %r" % (path,))
    parent = os.path.dirname(os.path.abspath(path))
    if os.path.islink(parent):
        raise JobError("refusing to write JSON into symbolic link directory: %r" % (parent,))
    fd, tmp = tempfile.mkstemp(prefix=".blender-res-", suffix=".tmp", dir=parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, indent=2, sort_keys=True)
            fh.write("\n")
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise


def list_shape_keys():
    """Sorted unique shape-key names (Basis excluded) over all key owners."""
    names = set()
    owners = {}
    for coll in (bpy.data.meshes, bpy.data.curves, bpy.data.lattices):
        for owner in coll:
            keys = getattr(owner, "shape_keys", None)
            if keys is None:
                continue
            for kb in keys.key_blocks:
                if kb == keys.reference_key:
                    continue
                names.add(kb.name)
                owners.setdefault(kb.name, []).append(owner.name)
    return sorted(names), {k: sorted(v) for k, v in sorted(owners.items())}


def _key_blocks_named(name):
    found = []
    for coll in (bpy.data.meshes, bpy.data.curves, bpy.data.lattices):
        for owner in coll:
            keys = getattr(owner, "shape_keys", None)
            if keys is None:
                continue
            kb = keys.key_blocks.get(name)
            if kb is not None and kb != keys.reference_key:
                found.append(kb)
    return found


def _is_number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


BASIC_SHAPES = ("closed", "half", "open")
ENTRY_KEYS = {"basic_shape", "cc4_rlpy", "blender_headless"}
TOP_KEYS = {"schema_version", "shapes", "cameras", "mic_object"}


def _weights(shape, values):
    where = "mapping.shapes[%r]" % (shape,)
    if not isinstance(values, dict):
        raise JobError("%s shape_keys must be an object" % (where,))
    for key, value in values.items():
        if not isinstance(key, str) or not key:
            raise JobError("%s has an empty shape-key name" % (where,))
        if not _is_number(value) or not 0.0 <= value <= 1.0:
            raise JobError("%s[%r] must be a number within [0, 1]" % (where, key))
    return dict(values)


def _shared_shape_keys(shape, entry):
    """Validate one shared mapping entry (matching animepipe/mouthset/mapping.py)
    and return its blender_headless shape-key weights."""
    where = "mapping.shapes[%r]" % (shape,)
    if not isinstance(entry, dict):
        raise JobError("%s must be an object" % (where,))
    if set(entry) != ENTRY_KEYS:
        raise JobError(
            "%s must have exactly basic_shape, cc4_rlpy and blender_headless "
            "(legacy flat format is not supported)" % (where,)
        )
    if entry["basic_shape"] not in BASIC_SHAPES:
        raise JobError("%s.basic_shape must be closed, half or open" % (where,))
    cc4 = entry["cc4_rlpy"]
    if not isinstance(cc4, dict) or set(cc4) - {"viseme", "sliders"}:
        raise JobError("%s.cc4_rlpy must be an object with only viseme and sliders" % (where,))
    if "viseme" in cc4:
        vis = cc4["viseme"]
        if not isinstance(vis, str) or not vis.strip():
            raise JobError("%s.cc4_rlpy.viseme must be a non-blank string" % (where,))
        if vis == "neutral" and shape not in ("closed", "X"):
            raise JobError("%s.cc4_rlpy.viseme 'neutral' is only valid for closed and X" % (where,))
    cc4_sliders = _weights(shape, cc4.get("sliders", {}))
    if shape not in ("closed", "X") and not cc4_sliders:
        raise JobError("%s.cc4_rlpy.sliders must be non-empty for non-neutral shape" % (where,))
    blender = entry["blender_headless"]
    if not isinstance(blender, dict) or set(blender) - {"shape_keys", "bone_poses", "armature"}:
        raise JobError("%s.blender_headless has unknown fields" % (where,))
    if "bone_poses" in blender:
        _weights(shape, blender["bone_poses"])
    if "armature" in blender and (not isinstance(blender["armature"], str) or not blender["armature"].strip()):
        raise JobError("%s.blender_headless.armature must be a non-blank string" % (where,))
    return _weights(shape, blender.get("shape_keys", {}))


def validate_mapping(mapping):
    """Validate the canonical shared mapping format; return (shape -> shape_keys, cameras, mic)."""
    if not isinstance(mapping, dict):
        raise JobError("mapping must be a JSON object")
    extra = set(mapping) - TOP_KEYS
    if extra:
        raise JobError("mapping has unknown field(s): %s" % (", ".join(sorted(extra)),))
    version = mapping.get("schema_version")
    if not isinstance(version, int) or isinstance(version, bool) or version != 1:
        raise JobError("mapping.schema_version must be 1")
    shapes = mapping.get("shapes")
    if not isinstance(shapes, dict) or not shapes:
        raise JobError("mapping.shapes must be a non-empty object")
    unknown = [s for s in shapes if s not in SHAPES]
    if unknown:
        raise JobError("mapping.shapes has unknown shape(s): %s" % (", ".join(sorted(map(str, unknown))),))
    missing = [s for s in SHAPES if s not in shapes]
    if missing:
        raise JobError("mapping.shapes is missing shape(s): %s" % (", ".join(missing),))
    shapes_map = {shape: _shared_shape_keys(shape, shapes[shape]) for shape in SHAPES}
    cameras = mapping.get("cameras", {})
    if not isinstance(cameras, dict):
        raise JobError("mapping.cameras must be an object")
    for angle, cam in cameras.items():
        if angle not in ANGLES or not isinstance(cam, str) or not cam.strip():
            raise JobError("mapping.cameras entry %r is invalid" % (angle,))
    mic = mapping.get("mic_object")
    if "mic_object" in mapping and (not isinstance(mic, str) or not mic.strip()):
        raise JobError("mapping.mic_object must be a non-blank string")
    return shapes_map, cameras, mic


def mapped_key_names(shapes_map, shapes=None):
    """Shape-key names used by the given shapes (default: every mapped shape)."""
    names = set()
    for shape in (shapes_map if shapes is None else shapes):
        names.update(shapes_map[shape].keys())
    return sorted(names)


def choose_camera(scene, angle, cameras, camera_req):
    wanted = None
    if isinstance(camera_req, dict) and camera_req.get("camera_id"):
        wanted = camera_req["camera_id"]
    elif angle in cameras:
        wanted = cameras[angle]
    if wanted is not None:
        obj = bpy.data.objects.get(wanted)
        if obj is None or obj.type != "CAMERA" or obj.name not in scene.objects:
            raise JobError("camera %r for angle %r not found in the template scene" % (wanted, angle))
        return obj
    raise JobError("no camera is mapped for angle %r (refusing to fall back to scene camera)" % (angle,))


def apply_camera_overrides(cam, camera_req):
    if not isinstance(camera_req, dict):
        return
    if "position" in camera_req:
        cam.location = [float(v) for v in camera_req["position"]]
    if "rotation_deg" in camera_req:
        cam.rotation_mode = "XYZ"
        cam.rotation_euler = [math.radians(float(v)) for v in camera_req["rotation_deg"]]
    if "lens_mm" in camera_req:
        cam.data.lens = float(camera_req["lens_mm"])
    if "orthographic" in camera_req:
        cam.data.type = "ORTHO" if camera_req["orthographic"] else "PERSP"
    if "ortho_scale" in camera_req:
        cam.data.ortho_scale = float(camera_req["ortho_scale"])


def apply_deterministic_settings(scene, width, height):
    """Pin settings that could vary run to run; never change the engine."""
    render = scene.render
    render.threads_mode = "FIXED"
    render.threads = 1
    render.resolution_x = int(width)
    render.resolution_y = int(height)
    render.resolution_percentage = 100
    render.film_transparent = True
    render.use_motion_blur = False
    render.use_border = False
    render.use_stamp = False
    render.use_compositing = False
    render.use_sequencer = False
    scene.use_nodes = False
    render.image_settings.file_format = "PNG"
    render.image_settings.color_mode = "RGBA"
    render.image_settings.color_depth = "8"
    render.image_settings.compression = 15
    engine = render.engine
    if engine == "CYCLES":
        scene.cycles.device = "CPU"
        scene.cycles.seed = 0
        scene.cycles.use_animated_seed = False
        scene.cycles.use_denoising = False
        scene.cycles.use_adaptive_sampling = False
    elif engine == "BLENDER_EEVEE":
        if hasattr(scene.eevee, "time_limit"):
            scene.eevee.time_limit = 0
    return engine


def strip_png_metadata(path):
    with open(path, "rb") as fh:
        data = fh.read()
    if not data.startswith(PNG_SIGNATURE):
        raise JobError("render output is not a PNG: %s" % os.path.basename(path))
    out = bytearray(PNG_SIGNATURE)
    pos = len(PNG_SIGNATURE)
    color_type = None
    bit_depth = None
    while pos + 8 <= len(data):
        length = struct.unpack(">I", data[pos:pos + 4])[0]
        ctype = data[pos + 4:pos + 8]
        chunk = data[pos:pos + 12 + length]
        if ctype == b"IHDR":
            bit_depth = data[pos + 8 + 8]
            color_type = data[pos + 8 + 9]
        if ctype in PNG_KEEP_CHUNKS:
            out += chunk
        pos += 12 + length
        if ctype == b"IEND":
            break
    with open(path, "wb") as fh:
        fh.write(bytes(out))
    return bit_depth, color_type


def _decode_rgba_alpha(path):
    """Return (width, height, alpha_min, alpha_max) for an 8-bit RGBA PNG."""
    with open(path, "rb") as fh:
        data = fh.read()
    pos = len(PNG_SIGNATURE)
    idat = bytearray()
    width = height = None
    while pos + 8 <= len(data):
        length = struct.unpack(">I", data[pos:pos + 4])[0]
        ctype = data[pos + 4:pos + 8]
        body = data[pos + 8:pos + 8 + length]
        if ctype == b"IHDR":
            width, height, depth, ctype_color, _, _, interlace = struct.unpack(">IIBBBBB", body)
            if depth != 8 or ctype_color != 6 or interlace != 0:
                raise JobError("render output is not 8-bit non-interlaced RGBA")
        elif ctype == b"IDAT":
            idat += body
        pos += 12 + length
    raw = zlib.decompress(bytes(idat))
    stride = width * 4
    prev = bytearray(stride)
    amin, amax = 255, 0
    off = 0
    for _ in range(height):
        ftype = raw[off]
        line = bytearray(raw[off + 1:off + 1 + stride])
        off += 1 + stride
        for i in range(stride):
            a = line[i - 4] if i >= 4 else 0
            b = prev[i]
            c = prev[i - 4] if i >= 4 else 0
            if ftype == 1:
                line[i] = (line[i] + a) & 0xFF
            elif ftype == 2:
                line[i] = (line[i] + b) & 0xFF
            elif ftype == 3:
                line[i] = (line[i] + ((a + b) >> 1)) & 0xFF
            elif ftype == 4:
                p = a + b - c
                pa, pb, pc = abs(p - a), abs(p - b), abs(p - c)
                pred = a if (pa <= pb and pa <= pc) else (b if pb <= pc else c)
                line[i] = (line[i] + pred) & 0xFF
            elif ftype != 0:
                raise JobError("bad PNG filter")
        for i in range(3, stride, 4):
            amin = min(amin, line[i])
            amax = max(amax, line[i])
        prev = line
    return width, height, amin, amax


def run_list(job):
    names, owners = list_shape_keys()
    return {
        "ok": True,
        "mode": "list",
        "blender_version": bpy.app.version_string,
        "shape_keys": names,
        "shape_key_owners": owners,
        "engine": bpy.context.scene.render.engine,
        "cameras": sorted(o.name for o in bpy.context.scene.objects if o.type == "CAMERA"),
        "objects": sorted(o.name for o in bpy.context.scene.objects),
    }


def run_render(job):
    scene = bpy.context.scene
    shapes_map, cameras, mic_name = validate_mapping(job.get("mapping"))
    shapes = job.get("shapes")
    if not isinstance(shapes, list) or not shapes or len(set(shapes)) != len(shapes):
        raise JobError("job.shapes must be a non-empty list of unique shapes")
    for shape in shapes:
        if shape not in SHAPES:
            raise JobError("unknown shape %r" % (shape,))
        if shape not in shapes_map:
            raise JobError("mapping has no entry for requested shape %r" % (shape,))
    angle = job.get("angle")
    if angle not in ANGLES:
        raise JobError("unknown angle %r" % (angle,))
    resolution = job.get("resolution")
    if (not isinstance(resolution, list) or len(resolution) != 2
            or not all(isinstance(v, int) and not isinstance(v, bool) and v >= 1 for v in resolution)):
        raise JobError("job.resolution must be [width, height] with positive integers")
    mic_variant = job.get("mic_variant", False)
    if not isinstance(mic_variant, bool):
        raise JobError("job.mic_variant must be a boolean")
    output_dir = job.get("output_dir")
    if not isinstance(output_dir, str) or not output_dir:
        raise JobError("job.output_dir must be a non-empty path")

    present, _owners = list_shape_keys()
    required = mapped_key_names(shapes_map, shapes)
    missing = [name for name in required if name not in present]
    if missing:
        raise JobError("missing shape keys in template: %s" % ", ".join(missing))

    mic = None
    if mic_name is not None:
        mic = bpy.data.objects.get(mic_name)
    if mic_variant and mic is None:
        raise JobError("mic_variant requested but microphone object %r is not in the template" % (mic_name,))
    if mic is not None:
        mic.hide_render = not mic_variant

    cam = choose_camera(scene, angle, cameras, job.get("camera"))
    scene.camera = cam
    apply_camera_overrides(cam, job.get("camera"))
    engine = apply_deterministic_settings(scene, resolution[0], resolution[1])

    reset_names = [n for n in mapped_key_names(shapes_map) if n in present]
    os.makedirs(output_dir, exist_ok=True)
    prefix = "mouth_mic_" if mic_variant else "mouth_"
    files = {}
    for shape in shapes:
        for name in reset_names:
            for kb in _key_blocks_named(name):
                kb.value = 0.0
        for name, value in shapes_map[shape].items():
            for kb in _key_blocks_named(name):
                kb.value = float(value)
        bpy.context.view_layer.update()
        path = os.path.join(output_dir, prefix + shape + ".png")
        if os.path.exists(path):
            os.remove(path)
        scene.render.filepath = path
        bpy.ops.render.render(write_still=True)
        if not os.path.isfile(path):
            raise JobError("render produced no file for shape %r" % (shape,))
        depth, color_type = strip_png_metadata(path)
        if depth != 8 or color_type != 6:
            raise JobError("render for shape %r is not 8-bit RGBA (depth %r, color type %r)" % (shape, depth, color_type))
        width, height, amin, amax = _decode_rgba_alpha(path)
        if [width, height] != [resolution[0], resolution[1]]:
            raise JobError("render for shape %r has size %dx%d" % (shape, width, height))
        files[shape] = {
            "name": os.path.basename(path),
            "sha256": _sha256(path),
            "width": width,
            "height": height,
            "alpha_min": amin,
            "alpha_max": amax,
        }
    return {
        "ok": True,
        "mode": "render",
        "blender_version": bpy.app.version_string,
        "engine": engine,
        "camera": cam.name,
        "angle": angle,
        "mic_variant": mic_variant,
        "shape_keys": present,
        "required_shape_keys": required,
        "files": files,
        "settings": {
            "threads": scene.render.threads,
            "film_transparent": bool(scene.render.film_transparent),
            "png_metadata_stripped": True,
        },
    }


def main():
    argv = sys.argv
    if "--" not in argv or len(argv) <= argv.index("--") + 1:
        sys.stderr.write("render_mouths.py: missing job file after --\n")
        return EXIT_FAILURE
    job_path = argv[argv.index("--") + 1]
    result_path = None
    try:
        with open(job_path, "r", encoding="utf-8") as fh:
            job = json.load(fh)
        if not isinstance(job, dict):
            raise JobError("job must be a JSON object")
        result_path = job.get("result_path")
        if not isinstance(result_path, str) or not result_path:
            raise JobError("job.result_path must be a non-empty path")
        mode = job.get("mode")
        if mode == "list":
            result = run_list(job)
        elif mode == "render":
            result = run_render(job)
        else:
            raise JobError("job.mode must be 'list' or 'render'")
    except Exception as exc:  # fail closed on any error
        message = "%s: %s" % (type(exc).__name__, exc)
        sys.stderr.write("render_mouths.py failed: %s\n" % message)
        if isinstance(result_path, str) and result_path:
            try:
                _write_json(result_path, {"ok": False, "error": message})
            except OSError:
                pass
        return EXIT_FAILURE
    _write_json(result_path, result)
    return 0


if __name__ == "__main__":
    code = main()
    if code:
        sys.exit(code)
