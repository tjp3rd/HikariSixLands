"""Regression tests for W1-G fix round Commit 5 (pack_writer, receipt, post mouth_box, pending marker, Blender/CC4 hardening)."""

from __future__ import annotations

import io
import json
import os
from pathlib import Path

import numpy as np
import pytest
from PIL import Image

from animepipe.mouthset import pack_writer, post, receipt as receipt_mod
from animepipe.mouthset.backend_base import BackendCapabilities, MouthSetRequest, MouthSetResult
from animepipe.mouthset.backends import blender_headless as bh
from animepipe.mouthset.backends import cc4_rlpy
from animepipe.mouthset.renderer import MouthSetError, RenderOptions, render_mouth_set
from animepipe.puppet_2d import renderer as puppet_renderer


def _rgba_png(w: int = 16, h: int = 16, rgba=(200, 50, 50, 255)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGBA", (w, h), rgba).save(buf, format="PNG")
    return buf.getvalue()


def _valid_anchors(w: int = 16, h: int = 16) -> dict:
    return {
        "mouth_center": {"x": w // 2, "y": h // 2},
        "mouth_box": {"x": w // 2, "y": h // 2, "w": w, "h": h},
        "coordinate_space": "patch_px",
    }


def test_pack_writer_validates_manifest_before_writing_patches(tmp_path: Path):
    pack = tmp_path / "pack"
    patches = {"closed": _rgba_png(), "open": _rgba_png()}
    with pytest.raises(pack_writer.PackWriteError, match="mouthset_manifest schema"):
        pack_writer.write_mouth_set(
            pack,
            character_id="placeholder_a",
            angle="front",
            backend="cc4_rlpy",
            patches=patches,
            patch_size=(16, 16),
            anchors=_valid_anchors(),
            camera_id="../bad",
        )
    target = pack / "mouths" / "placeholder_a" / "front"
    assert not list(target.glob("*.png")) if target.exists() else True


def test_pack_writer_removes_stale_owned_pngs_on_fewer_shapes_rerun(tmp_path: Path):
    pack = tmp_path / "pack"
    pack_writer.write_mouth_set(
        pack,
        character_id="placeholder_a",
        angle="front",
        backend="cc4_rlpy",
        patches={"closed": _rgba_png(), "half": _rgba_png(), "open": _rgba_png()},
        patch_size=(16, 16),
        anchors=_valid_anchors(),
    )
    target = pack / "mouths" / "placeholder_a" / "front"
    assert (target / "mouth_half.png").is_file()

    # Rerun with fewer shapes (drop "half")
    pack_writer.write_mouth_set(
        pack,
        character_id="placeholder_a",
        angle="front",
        backend="cc4_rlpy",
        patches={"closed": _rgba_png(), "open": _rgba_png()},
        patch_size=(16, 16),
        anchors=_valid_anchors(),
    )
    assert not (target / "mouth_half.png").exists()
    pack_manifest = json.loads((pack / "manifest.json").read_text(encoding="utf-8"))
    assert "mouths/placeholder_a/front/mouth_half.png" not in pack_manifest["files"]
    assert "mouths/placeholder_a/front/mouth_closed.png" in pack_manifest["files"]


@pytest.mark.skipif(os.name != "posix", reason="POSIX symlink test")
def test_pack_writer_and_receipt_refuse_symlinked_dirs(tmp_path: Path):
    outside = tmp_path / "outside"
    outside.mkdir()
    pack = tmp_path / "pack"
    pack.mkdir()
    (pack / "mouths").symlink_to(outside)
    with pytest.raises(pack_writer.PackWriteError, match="symbolic link"):
        pack_writer.write_mouth_set(
            pack,
            character_id="placeholder_a",
            angle="front",
            backend="cc4_rlpy",
            patches={"closed": _rgba_png()},
            patch_size=(16, 16),
            anchors=_valid_anchors(),
        )

    rec_dir = tmp_path / "rec_pack"
    rec_dir.mkdir()
    (rec_dir / "receipts").symlink_to(outside)
    rec = receipt_mod.build_receipt(
        job_id="job_1",
        input_hash="a" * 64,
        backend_requested="auto",
        backend_used="cc4_rlpy",
        passed=True,
        errors=[],
        fallbacks=[],
        attempts=[],
        capabilities={},
        software_versions={},
        character_sha256="b" * 64,
        license_record={"items": []},
        mapping_sha256="c" * 64,
        settings_sha256={},
    )
    with pytest.raises(receipt_mod.ReceiptError, match="symbolic link"):
        receipt_mod.write_receipt(rec_dir / "receipts" / "r.json", rec)


def test_mouth_box_uses_centre_and_matches_puppet_2d_renderer():
    box = post.patch_box((40, 30), (16, 10), (80, 60))
    px = post.register_anchors(box, mouth_center=(40, 30), coordinate_space="base_still_px")
    assert px["mouth_box"] == {"x": 40.0, "y": 30.0, "w": 16, "h": 10}

    norm = post.register_anchors(
        box,
        mouth_center=(40, 30),
        coordinate_space="base_still_normalized",
        base_still_size=(80, 60),
    )
    assert norm["mouth_box"]["x"] == round(40 / 80, 6)
    assert norm["mouth_box"]["y"] == round(30 / 60, 6)

    # Copy anchors["mouth_box"] directly into puppet_2d._draw_mouth and verify
    # the mouth sprite is pasted centred at (40, 30).
    canvas = np.zeros((60, 80, 3), dtype=np.uint8)
    fg = np.zeros((60, 80, 4), dtype=np.uint8)
    sprite = np.full((10, 16, 4), (255, 0, 0, 255), dtype=np.uint8)
    puppet_renderer._draw_mouth(canvas, fg, 0, 0, "open", {"mouth_box": px["mouth_box"]}, sprite)
    # Expected sprite bounds: x in [40 - 8, 40 + 8) = [32, 48), y in [30 - 5, 30 + 5) = [25, 35)
    assert canvas[30, 40, 0] == 255
    assert canvas[25, 32, 0] == 255
    assert canvas[34, 47, 0] == 255
    assert canvas[24, 32, 0] == 0
    assert canvas[25, 31, 0] == 0
    assert canvas[35, 47, 0] == 0
    assert canvas[34, 48, 0] == 0


def test_renderer_rejects_unexpected_pending_marker(tmp_path: Path):
    work = tmp_path / "work"
    marker = work / "job_bad_marker" / "cc4_rlpy_pending"
    marker.parent.mkdir(parents=True)
    marker.write_text("bogus_attempt_999\n", encoding="utf-8")

    char_file = tmp_path / "char.blend"
    char_file.write_bytes(b"fake")
    import hashlib
    sha = hashlib.sha256(char_file.read_bytes()).hexdigest()

    class _Dummy:
        def __init__(self, name): self.name = name
        def capabilities(self, req): return BackendCapabilities(backend=self.name, capable=True, software_version="1.0", license_ok=True)
        def render(self, req): raise AssertionError("should not render")

    req = MouthSetRequest(
        job_id="job_bad_marker",
        character_id="placeholder_a",
        character_ref=char_file,
        character_sha256=sha,
        angle="front",
        shapes=("closed",),
        resolution=(32, 32),
        work_dir=work,
        license_record={"items": [{"item_id": "x", "tier": "Standard"}]},
    )
    opts = RenderOptions(pack_dir=tmp_path / "pack", mouth_center=(16, 16), patch_size=(8, 8), run_mode="test")
    with pytest.raises(MouthSetError, match="unexpected pending marker"):
        render_mouth_set(req, opts, {"blender_headless": _Dummy("blender_headless"), "cc4_rlpy": _Dummy("cc4_rlpy")})


def test_blender_license_empty_items_and_no_symlink_job_and_fsync_cc4(tmp_path: Path):
    ok, reason = bh.check_license({"cc4_edition": "standard", "items": []})
    assert ok is False
    assert "empty" in reason

    # Symlink job file and dangling result symlink rejected by _run_job
    if os.name == "posix":
        work = tmp_path / "work"
        work.mkdir()
        outside = tmp_path / "outside.json"
        outside.write_text("keep", encoding="utf-8")
        (work / "blender_job_probe.json").symlink_to(outside)
        backend = bh.BlenderHeadlessBackend()
        with pytest.raises(bh.BlenderBackendError, match="symbolic link"):
            backend._run_job("blender", tmp_path / "t.blend", work, {"mode": "probe"}, 5.0)
        assert outside.read_text(encoding="utf-8") == "keep"

        (work / "blender_job_probe.json").unlink()
        (work / "blender_result_probe.json").symlink_to(tmp_path / "nonexistent_target.json")
        with pytest.raises(bh.BlenderBackendError, match="symbolic link"):
            backend._run_job("blender", tmp_path / "t.blend", work, {"mode": "probe"}, 5.0)

    # Verify render_mouths_cc4.write_atomic calls os.fsync and render_mouths.py disables compositor/sequencer
    cc4_src = cc4_rlpy.PLUGIN_PATH.read_text(encoding="utf-8")
    assert "os.fsync(stream.fileno())" in cc4_src
    bl_src = (cc4_rlpy.PLUGIN_PATH.parent.parent / "blender_scripts" / "render_mouths.py").read_text(encoding="utf-8")
    assert "render.use_compositing = False" in bl_src
    assert "render.use_sequencer = False" in bl_src
    assert "scene.use_nodes = False" in bl_src
    assert "refusing to fall back to scene camera" in bl_src
    ph_src = (cc4_rlpy.PLUGIN_PATH.parent.parent / "blender_scripts" / "make_placeholder_template.py").read_text(encoding="utf-8")
    assert "refusing to overwrite existing template" in ph_src
