"""Build a synthetic placeholder mouth-set template (.blend) for tests.

Runs inside Blender, stdlib only:
    blender -b --factory-startup -P make_placeholder_template.py -- <out.blend> [options.json]

The scene is a plain UV-sphere "head" with mouth shape keys, a small cube as a
microphone placeholder, three orthographic cameras (cam_front,
cam_three_quarter, cam_profile) and one sun light. It contains no real
character and no story content.

options.json (optional):
    engine            BLENDER_WORKBENCH (default), BLENDER_EEVEE or CYCLES
    shape_keys        list of shape-key names to create (default: the
                      placeholder mapping names mouth_half, mouth_open,
                      mouth_A .. mouth_H, mouth_X)
    omit_mic          true to leave the microphone object out
    resolution        [width, height] saved in the template (default 64x64)
    embedded_script   true to add a registered text block that writes
                      <out.blend>.autorun when Blender auto-runs scripts
"""

import json
import math
import os
import sys

import bpy

DEFAULT_KEYS = ["mouth_half", "mouth_open"] + ["mouth_" + c for c in "ABCDEFGHX"]
ENGINES = ("BLENDER_WORKBENCH", "BLENDER_EEVEE", "CYCLES")
CAMERAS = (
    ("cam_front", (0.0, -4.0, 0.0), (math.pi / 2, 0.0, 0.0)),
    ("cam_three_quarter", (-2.8284, -2.8284, 0.0), (math.pi / 2, 0.0, -math.pi / 4)),
    ("cam_profile", (-4.0, 0.0, 0.0), (math.pi / 2, 0.0, -math.pi / 2)),
)


def _deform(index, kb, key_index):
    """Move lower-front vertices in a key-specific, deterministic way."""
    for i, v in enumerate(kb.data):
        if v.co.z < -0.2 and v.co.y < -0.2:
            v.co.z -= 0.05 * (key_index + 1)
            v.co.x *= 1.0 + 0.02 * ((key_index % 3) - 1)


def build(out_path, options):
    engine = options.get("engine", "BLENDER_WORKBENCH")
    if engine not in ENGINES:
        raise SystemExit("unknown engine %r" % (engine,))
    keys = options.get("shape_keys", DEFAULT_KEYS)
    if not isinstance(keys, list) or not all(isinstance(k, str) and k for k in keys):
        raise SystemExit("shape_keys must be a list of non-empty strings")
    resolution = options.get("resolution", [64, 64])

    bpy.ops.wm.read_factory_settings(use_empty=True)
    scene = bpy.context.scene

    bpy.ops.mesh.primitive_uv_sphere_add(segments=16, ring_count=8, radius=1.0)
    head = bpy.context.active_object
    head.name = "placeholder_head"
    head.shape_key_add(name="Basis")
    for index, name in enumerate(keys):
        kb = head.shape_key_add(name=name)
        kb.value = 0.0
        _deform(index, kb, index)

    if not options.get("omit_mic", False):
        bpy.ops.mesh.primitive_cube_add(size=0.3, location=(0.0, -1.35, -0.45))
        mic = bpy.context.active_object
        mic.name = "mic_placeholder"
        mic.hide_render = True

    for name, loc, rot in CAMERAS:
        cam_data = bpy.data.cameras.new(name)
        cam_data.type = "ORTHO"
        cam_data.ortho_scale = 3.0
        cam = bpy.data.objects.new(name, cam_data)
        cam.location = loc
        cam.rotation_euler = rot
        scene.collection.objects.link(cam)
        if name == "cam_front":
            scene.camera = cam

    light_data = bpy.data.lights.new("placeholder_key", "SUN")
    light = bpy.data.objects.new("placeholder_key", light_data)
    light.rotation_euler = (0.8, 0.2, 0.3)
    scene.collection.objects.link(light)

    scene.render.engine = engine
    scene.render.resolution_x = int(resolution[0])
    scene.render.resolution_y = int(resolution[1])
    scene.render.film_transparent = True
    scene.render.image_settings.file_format = "PNG"
    scene.render.image_settings.color_mode = "RGBA"
    if engine == "CYCLES":
        scene.cycles.samples = int(options.get("samples", 16))
    elif engine == "BLENDER_EEVEE":
        scene.eevee.taa_render_samples = int(options.get("samples", 16))

    if options.get("embedded_script", False):
        marker = os.path.abspath(out_path) + ".autorun"
        text = bpy.data.texts.new("placeholder_autorun.py")
        text.write("import bpy\n\n\ndef _mark():\n    with open(%r, 'w') as fh:\n        fh.write('ran')\n\n\n_mark()\n" % marker)
        text.use_module = True

    abs_out = os.path.abspath(out_path)
    if (os.path.exists(abs_out) or os.path.islink(abs_out)) and not options.get("overwrite", False):
        raise SystemExit(f"refusing to overwrite existing template {abs_out!r}; pass overwrite=true to replace")
    bpy.context.preferences.filepaths.save_version = 0
    bpy.ops.wm.save_as_mainfile(filepath=abs_out, check_existing=False)
    print("PLACEHOLDER_SAVED", os.path.abspath(out_path), engine)


def main():
    argv = sys.argv
    args = argv[argv.index("--") + 1:] if "--" in argv else []
    if not args:
        raise SystemExit("usage: make_placeholder_template.py -- <out.blend> [options.json]")
    options = {}
    if len(args) > 1:
        with open(args[1], "r", encoding="utf-8") as fh:
            options = json.load(fh)
    build(args[0], options)


if __name__ == "__main__":
    main()
