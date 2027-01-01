"""Red-to-green regression tests for PLAN-v3 architecture lock R5 (C10: backend-reported template_sha256)."""

from __future__ import annotations

import hashlib
import io
import types
from pathlib import Path

import pytest
from PIL import Image

from animepipe.mouthset.backend_base import BackendCapabilities, MouthSetRequest, MouthSetResult
from animepipe.mouthset.backends import cc4_rlpy
from animepipe.mouthset.pack_writer import manifest_errors
from animepipe.mouthset.renderer import MouthSetRenderError, RenderOptions, render_mouth_set


def _make_req(tmp_path: Path, ext: str = ".blend") -> MouthSetRequest:
    char_file = tmp_path / f"template{ext}"
    char_file.write_bytes(b"placeholder-template-bytes-r5")
    sha = hashlib.sha256(char_file.read_bytes()).hexdigest()
    return MouthSetRequest(
        job_id="job_r5",
        character_id="placeholder_a",
        character_ref=char_file,
        character_sha256=sha,
        angle="front",
        shapes=("closed", "open"),
        resolution=(32, 32),
        work_dir=tmp_path / "work",
        license_record={"cc4_edition": "standard", "license_ref": "R-TEST-R5", "items": [{"item_id": "i1", "tier": "Standard"}]},
    )


def _png_bytes(idx: int) -> bytes:
    img = Image.new("RGBA", (32, 32), (0, 0, 0, 0))
    for x in range(14, 18):
        for y in range(14, 16 + idx * 2):
            img.putpixel((x, y), (140 + idx * 10, 90, 90, 255))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


class _ConfigurableTemplateBackend:
    def __init__(self, name: str, reported_template_sha: str | None):
        self.name = name
        self.run_mode = "test"
        self.reported_template_sha = reported_template_sha

    def capabilities(self, request: MouthSetRequest) -> BackendCapabilities:
        return BackendCapabilities(
            backend=self.name,
            capable=True,
            software_version="5.3.1",
            license_ok=True,
            checks={"run_mode": "test", "test_only": True},
        )

    def render(self, request: MouthSetRequest) -> MouthSetResult:
        out_dir = Path(request.work_dir) / self.name
        out_dir.mkdir(parents=True, exist_ok=True)
        paths = {}
        for i, s in enumerate(request.shapes):
            p = out_dir / f"{s}.png"
            p.write_bytes(_png_bytes(i))
            paths[s] = p
        receipt = {"software_version": "5.3.1"}
        if self.reported_template_sha is not None:
            receipt["template_sha256"] = self.reported_template_sha
        return MouthSetResult(
            backend=self.name,
            software_version="5.3.1",
            files=paths,
            receipt=receipt,
        )


def test_r5_missing_backend_template_sha256_fails_without_writing_pack(tmp_path: Path):
    req = _make_req(tmp_path, ".blend")
    pack_dir = tmp_path / "pack_missing"
    opts = RenderOptions(
        pack_dir=pack_dir,
        mouth_center=(16, 16),
        patch_size=(8, 8),
        backend="blender_headless",
        allow_fallback=False,
        run_mode="test",
    )
    backend = _ConfigurableTemplateBackend("blender_headless", reported_template_sha=None)
    with pytest.raises(MouthSetRenderError) as exc_info:
        render_mouth_set(req, opts, {"blender_headless": backend})
    assert any("template_sha256" in e for e in exc_info.value.receipt["errors"])
    assert not (pack_dir / "mouths").exists()


def test_r5_mismatched_backend_template_sha256_fails_without_writing_pack(tmp_path: Path):
    req = _make_req(tmp_path, ".blend")
    pack_dir = tmp_path / "pack_mismatch"
    opts = RenderOptions(
        pack_dir=pack_dir,
        mouth_center=(16, 16),
        patch_size=(8, 8),
        backend="blender_headless",
        allow_fallback=False,
        run_mode="test",
    )
    wrong_sha = "0" * 64 if req.character_sha256 != "0" * 64 else "1" * 64
    backend = _ConfigurableTemplateBackend("blender_headless", reported_template_sha=wrong_sha)
    with pytest.raises(MouthSetRenderError) as exc_info:
        render_mouth_set(req, opts, {"blender_headless": backend})
    assert any("template_sha256" in e for e in exc_info.value.receipt["errors"])
    assert not (pack_dir / "mouths").exists()


def test_r5_cc4_backend_reports_verified_character_sha256_as_template_sha256(tmp_path: Path):
    req = _make_req(tmp_path, ".ccProject")
    pack_dir = tmp_path / "pack_cc4"
    cc4 = cc4_rlpy.CC4RLPyBackend(run_mode="test")
    opts = RenderOptions(
        pack_dir=pack_dir,
        mouth_center=(16, 16),
        patch_size=(8, 8),
        backend="cc4_rlpy",
        allow_fallback=False,
        run_mode="test",
    )

    # First call writes mouth_job.json and returns pending
    from animepipe.mouthset.renderer import MouthSetPending

    with pytest.raises(MouthSetPending) as pending_info:
        render_mouth_set(req, opts, {"cc4_rlpy": cc4})
    attempt_dir = pending_info.value.work_dir
    job_path = attempt_dir / "mouth_job.json"
    assert job_path.is_file()

    # Run the CC4 plugin script against a minimal stub API
    plugin = types.ModuleType("cc4_plugin_r5")
    plugin.__file__ = str(cc4_rlpy.PLUGIN_PATH)
    exec(compile(cc4_rlpy.PLUGIN_PATH.read_bytes(), str(cc4_rlpy.PLUGIN_PATH), "exec"), plugin.__dict__)

    mapping = cc4_rlpy.default_mapping()["shapes"]
    sliders = sorted({n for e in mapping.values() for n in e["cc4_rlpy"]["sliders"]})

    class _StubAPI:
        def __init__(self):
            self.idx = 0

        def load_character(self, path, kind):
            return None

        def expression_names(self):
            return sliders

        def viseme_names(self, aliases):
            return []

        def select_camera(self, camera_id):
            return None

        def set_microphone(self, visible):
            return None

        def apply(self, driver, controls, reset):
            return None

        def render(self, image_path: Path):
            image_path.write_bytes(_png_bytes(self.idx))
            self.idx += 1

        def software_version(self):
            return "Character Creator 4.5.0"

    plugin.run_job(job_path, api=_StubAPI())

    # Direct backend render reports verified character_sha256 as template_sha256
    direct_res = cc4.render(
        MouthSetRequest(
            job_id=req.job_id,
            character_id=req.character_id,
            character_ref=req.character_ref,
            character_sha256=req.character_sha256,
            angle=req.angle,
            shapes=req.shapes,
            resolution=req.resolution,
            work_dir=attempt_dir,
            license_record=req.license_record,
        )
    )
    assert direct_res.receipt["template_sha256"] == req.character_sha256

    # Shared renderer consumes backend-reported template_sha256 and writes schema-valid manifest
    outcome = render_mouth_set(req, opts, {"cc4_rlpy": cc4})
    assert outcome.manifest["template_sha256"] == req.character_sha256
    assert outcome.manifest["approval"] == {"status": "pending"}
    assert manifest_errors(outcome.manifest) == []
