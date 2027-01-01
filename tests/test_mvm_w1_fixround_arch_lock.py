"""Regression tests for PLAN-v3 architecture lock R3/R4/R5 (run modes, registry gate, Blender pin, manifest approval)."""

from __future__ import annotations

import hashlib
import io
import json
import sys
from pathlib import Path

import pytest
from PIL import Image

from animepipe.lipsync.component_registry import load_component_registry, parse_component_registry
from animepipe.mouthset.backend_base import BackendCapabilities, MouthSetRequest, MouthSetResult
from animepipe.mouthset.backends import blender_headless as bh
from animepipe.mouthset.backends import cc4_rlpy
from animepipe.mouthset.pack_writer import manifest_errors
from animepipe.mouthset.renderer import MouthSetRenderError, RenderOptions, render_mouth_set


def _make_fake_blender(tmp_path: Path, version_str: str) -> Path:
    safe = version_str.replace('.', '_').replace(' ', '_')
    script = tmp_path / f"fake_blender_{safe}.py"
    script.write_text(
        f"import sys\n"
        f"if '--version' in sys.argv:\n"
        f"    print('Blender {version_str}')\n"
        f"    sys.exit(0)\n"
        f"sys.exit(1)\n",
        encoding="utf-8",
    )
    wrapper = tmp_path / f"fake_blender_{safe}"
    wrapper.write_text(f"#!{sys.executable}\n" + script.read_text(encoding="utf-8"), encoding="utf-8")
    wrapper.chmod(0o755)
    return wrapper


def _synthetic_registry(*, blender_version: str | None = "5.2.3", blender_enabled: bool = True, cc4_enabled: bool = False):
    return parse_component_registry({
        "schema_version": 1,
        "components": [
            {
                "id": "blender",
                "kind": "renderer",
                "version": blender_version,
                "license": "GPL-3.0",
                "weights_license": "not_applicable",
                "license_status": "cleared" if blender_enabled else "unreviewed",
                "rights_record_id": "R-BLENDER" if blender_enabled else None,
                "install_env": "mvm-blender",
                "enabled": blender_enabled,
            },
            {
                "id": "cc_blender_tools",
                "kind": "plugin",
                "version": "2.4.4" if blender_enabled else None,
                "license": "GPL-3.0",
                "weights_license": "not_applicable",
                "license_status": "cleared" if blender_enabled else "unreviewed",
                "rights_record_id": "R-CC-TOOLS" if blender_enabled else None,
                "install_env": "mvm-cc-blender-tools",
                "enabled": blender_enabled,
            },
            {
                "id": "cc4_rlpy",
                "kind": "plugin",
                "version": "4.5.0" if cc4_enabled else None,
                "license": "Reallusion",
                "weights_license": "not_applicable",
                "license_status": "cleared" if cc4_enabled else "unreviewed",
                "rights_record_id": "R-CC4" if cc4_enabled else None,
                "install_env": "mvm-cc4-rlpy",
                "enabled": cc4_enabled,
            },
        ],
    })


def _make_req(tmp_path: Path, ext: str = ".blend") -> MouthSetRequest:
    char_file = tmp_path / f"template{ext}"
    char_file.write_bytes(b"placeholder-template-bytes")
    sha = hashlib.sha256(char_file.read_bytes()).hexdigest()
    return MouthSetRequest(
        job_id="job_arch_lock",
        character_id="placeholder_a",
        character_ref=char_file,
        character_sha256=sha,
        angle="front",
        shapes=("closed", "open"),
        resolution=(32, 32),
        work_dir=tmp_path / "work",
        license_record={"cc4_edition": "standard", "items": [{"item_id": "i1", "tier": "Standard"}]},
    )


def test_real_registry_remains_unmodified_and_production_fails_closed(tmp_path: Path):
    reg = load_component_registry()
    for cid in ("blender", "cc4_rlpy"):
        comp = next(c for c in reg.components if c.id == cid)
        assert comp.enabled is False
        assert comp.license_status == "unreviewed"

    req = _make_req(tmp_path, ".blend")
    # Default run_mode is "production" and fails closed on unmodified registry.
    bl = bh.BlenderHeadlessBackend()
    assert bl.run_mode == "production"
    caps_bl = bl.capabilities(req)
    assert caps_bl.capable is False
    assert any("registry:" in r for r in caps_bl.reasons)

    req_cc4 = _make_req(tmp_path, ".ccProject")
    cc4 = cc4_rlpy.CC4RLPyBackend()
    assert cc4.run_mode == "production"
    caps_cc4 = cc4.capabilities(req_cc4)
    assert caps_cc4.capable is False
    assert any("registry:" in r for r in caps_cc4.reasons)
    with pytest.raises(cc4_rlpy.CC4Error, match="production mode"):
        cc4.render(req_cc4)


def test_production_mode_requires_exact_registered_blender_5_2_lts_patch(tmp_path: Path):
    req = _make_req(tmp_path, ".blend")
    reg = _synthetic_registry(blender_version="5.2.3", blender_enabled=True)

    # Exact registered patch 5.2.3 passes software & registry checks
    fake_523 = _make_fake_blender(tmp_path, "5.2.3 LTS")
    bl_ok = bh.BlenderHeadlessBackend(blender_bin=fake_523, run_mode="production", registry=reg)
    caps_ok = bl_ok.capabilities(req)
    assert caps_ok.checks["registry"] is True
    assert caps_ok.checks["software"] is True
    assert caps_ok.software_version == "5.2.3"

    # Different 5.2 patch (5.2.4) rejected in production
    fake_524 = _make_fake_blender(tmp_path, "5.2.4 LTS")
    caps_524 = bh.BlenderHeadlessBackend(blender_bin=fake_524, run_mode="production", registry=reg).capabilities(req)
    assert caps_524.checks["software"] is False
    assert any("5.2.3" in r for r in caps_524.reasons)

    # 5.3.1 rejected in production
    fake_531 = _make_fake_blender(tmp_path, "5.3.1")
    caps_531 = bh.BlenderHeadlessBackend(blender_bin=fake_531, run_mode="production", registry=reg).capabilities(req)
    assert caps_531.checks["software"] is False


def test_test_mode_allows_only_5_2_lts_and_5_3_1_and_stamps_test_only(tmp_path: Path):
    req = _make_req(tmp_path, ".blend")
    for allowed_ver in ("5.2.0 LTS", "5.2.3 LTS", "5.3.1"):
        fake = _make_fake_blender(tmp_path, allowed_ver)
        caps = bh.BlenderHeadlessBackend(blender_bin=fake, run_mode="test").capabilities(req)
        assert caps.checks["software"] is True, allowed_ver
        assert caps.checks["test_only"] is True
        assert caps.checks["run_mode"] == "test"

    for blocked_ver in ("4.5.0", "5.1.9", "5.3.0", "5.4.0"):
        fake = _make_fake_blender(tmp_path, blocked_ver)
        caps = bh.BlenderHeadlessBackend(blender_bin=fake, run_mode="test").capabilities(req)
        assert caps.checks["software"] is False, blocked_ver


def test_renderer_enforces_registry_gate_and_writes_template_sha_and_pending_approval(tmp_path: Path):
    req = _make_req(tmp_path, ".blend")

    def _png(idx: int):
        img = Image.new("RGBA", (32, 32), (0, 0, 0, 0))
        for x in range(14, 18):
            for y in range(14, 16 + idx * 2):
                img.putpixel((x, y), (140 + idx * 10, 90, 90, 255))
        buf = io.BytesIO()
        img.save(buf, format="PNG")
        return buf.getvalue()

    class _FakeOK:
        def __init__(self, name, ver):
            self.name = name
            self.ver = ver
        def capabilities(self, request):
            return BackendCapabilities(backend=self.name, capable=True, software_version=self.ver, license_ok=True)
        def render(self, request):
            out_dir = Path(request.work_dir) / self.name
            out_dir.mkdir(parents=True, exist_ok=True)
            paths = {}
            for i, s in enumerate(request.shapes):
                p = out_dir / f"{s}.png"
                p.write_bytes(_png(i))
                paths[s] = p
            return MouthSetResult(
                backend=self.name,
                software_version=self.ver,
                files=paths,
                receipt={"software_version": self.ver, "template_sha256": request.character_sha256},
            )

    backends = {"blender_headless": _FakeOK("blender_headless", "5.3.1"), "cc4_rlpy": _FakeOK("cc4_rlpy", "4.5.0")}

    # Production mode (default) fails closed against unmodified registry
    prod_opts = RenderOptions(pack_dir=tmp_path / "prod_pack", mouth_center=(16, 16), patch_size=(8, 8))
    assert prod_opts.run_mode == "production"
    with pytest.raises(MouthSetRenderError, match="registry:"):
        render_mouth_set(req, prod_opts, backends)

    # Test mode succeeds, stamps test_only=True & run_mode="test" in receipt and pack manifest,
    # and writes template_sha256 + approval={"status":"pending"} into schema-valid mouth_set.json.
    test_opts = RenderOptions(pack_dir=tmp_path / "test_pack", mouth_center=(16, 16), patch_size=(8, 8), run_mode="test")
    outcome = render_mouth_set(req, test_opts, backends)
    assert outcome.receipt["run_mode"] == "test"
    assert outcome.receipt["test_only"] is True
    assert outcome.receipt["software_versions"]["blender_headless"] == "5.3.1"
    assert outcome.manifest["template_sha256"] == req.character_sha256
    assert outcome.manifest["approval"] == {"status": "pending"}
    assert manifest_errors(outcome.manifest) == []
    pack_manifest = json.loads((tmp_path / "test_pack" / "manifest.json").read_text(encoding="utf-8"))
    assert pack_manifest["run_mode"] == "test"
    assert pack_manifest["test_only"] is True
