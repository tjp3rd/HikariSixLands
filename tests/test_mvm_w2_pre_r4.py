"""Red-to-green regression tests for PLAN-v3 architecture lock R4 (C8: strict LTS parsing & full version in receipts)."""

from __future__ import annotations

import hashlib
import io
import sys
from pathlib import Path

import pytest
from PIL import Image

from animepipe.lipsync.component_registry import parse_component_registry
from animepipe.mouthset.backend_base import BackendCapabilities, MouthSetRequest, MouthSetResult
from animepipe.mouthset.backends import blender_headless as bh
from animepipe.mouthset.renderer import MouthSetRenderError, RenderOptions, render_mouth_set


def _make_fake_blender(tmp_path: Path, version_line: str, name: str) -> Path:
    wrapper = tmp_path / name
    wrapper.write_text(
        f"#!{sys.executable}\n"
        f"import json, sys\n"
        f"if '--version' in sys.argv:\n"
        f"    print({version_line!r})\n"
        f"    print('\\tbuild date: 2026-12-01')\n"
        f"    sys.exit(0)\n"
        f"job_path = sys.argv[-1]\n"
        f"job = json.loads(open(job_path, encoding='utf-8').read())\n"
        f"res = {{'ok': True, 'shape_keys': ['Jaw_Open', 'V_Open'], 'objects': ['cam_front']}}\n"
        f"open(job['result_path'], 'w', encoding='utf-8').write(json.dumps(res))\n"
        f"sys.exit(0)\n",
        encoding="utf-8",
    )
    wrapper.chmod(0o755)
    return wrapper


def _make_req(tmp_path: Path) -> MouthSetRequest:
    char_file = tmp_path / "template.blend"
    char_file.write_bytes(b"placeholder-template-bytes")
    sha = hashlib.sha256(char_file.read_bytes()).hexdigest()
    return MouthSetRequest(
        job_id="job_r4",
        character_id="placeholder_a",
        character_ref=char_file,
        character_sha256=sha,
        angle="front",
        shapes=("closed", "open"),
        resolution=(32, 32),
        work_dir=tmp_path / "work",
        license_record={"cc4_edition": "standard", "items": [{"item_id": "i1", "tier": "Standard"}]},
    )


def _cleared_blender_reg(version: str = "5.2.6"):
    return parse_component_registry({
        "schema_version": 1,
        "components": [
            {
                "id": "blender",
                "kind": "renderer",
                "version": version,
                "license": "GPL-3.0",
                "weights_license": "not_applicable",
                "license_status": "cleared",
                "rights_record_id": "R-BLENDER",
                "install_env": "mvm-blender",
                "enabled": True,
            },
            {
                "id": "cc_blender_tools",
                "kind": "plugin",
                "version": "2.4.4",
                "license": "GPL-3.0",
                "weights_license": "not_applicable",
                "license_status": "cleared",
                "rights_record_id": "R-CC-TOOLS",
                "install_env": "mvm-cc-blender-tools",
                "enabled": True,
            },
            {
                "id": "cc4_rlpy",
                "kind": "plugin",
                "version": None,
                "license": "Reallusion",
                "weights_license": "not_applicable",
                "license_status": "unreviewed",
                "rights_record_id": None,
                "install_env": "mvm-cc4-rlpy",
                "enabled": False,
            },
        ],
    })


@pytest.mark.parametrize(
    "bad_line",
    [
        "Blender 5.2.6",
        "Blender 5.2.6 Alpha",
        "Blender 5.2.6 LTS Alpha",
        "Blender 5.2.6 Beta",
        "Blender 5.2.6 RC1",
        "Blender 5.2.6 LTS Release Candidate",
        "Blender 5.2.6-rc.1 LTS",
        "Blender 5.3.1 Alpha",
        "Blender 5.3.1 Beta",
        "not blender",
    ],
)
def test_r4_strict_lts_parsing_rejects_non_lts_and_prereleases(tmp_path: Path, bad_line: str):
    req = _make_req(tmp_path)
    reg = _cleared_blender_reg("5.2.6")
    fake = _make_fake_blender(tmp_path, bad_line, "fake_bad")

    caps_prod = bh.BlenderHeadlessBackend(blender_bin=fake, run_mode="production", registry=reg).capabilities(req)
    assert caps_prod.checks["software"] is False, f"production must reject {bad_line!r}"
    assert caps_prod.checks["version_rejected"] is True
    assert caps_prod.checks["software_version_full"] == bad_line

    caps_test = bh.BlenderHeadlessBackend(blender_bin=fake, run_mode="test").capabilities(req)
    assert caps_test.checks["software"] is False, f"test mode must reject {bad_line!r}"
    assert caps_test.checks["software_version_full"] == bad_line


def test_r4_receipts_record_full_version_string_and_numeric_version(tmp_path: Path):
    req = _make_req(tmp_path)
    reg = _cleared_blender_reg("5.2.6")

    # 1. Production accepts exact "Blender 5.2.6 LTS" and records full + numeric version
    fake_lts = _make_fake_blender(tmp_path, "Blender 5.2.6 LTS", "fake_526_lts")
    bl_ok = bh.BlenderHeadlessBackend(blender_bin=fake_lts, run_mode="production", registry=reg)
    caps_ok = bl_ok.capabilities(req)
    assert caps_ok.checks["software"] is True
    assert caps_ok.software_version == "5.2.6"
    assert caps_ok.checks["software_version_full"] == "Blender 5.2.6 LTS"

    # 2. Failed receipt records full version string for rejected prerelease
    fake_alpha = _make_fake_blender(tmp_path, "Blender 5.2.6 Alpha", "fake_526_alpha")
    bl_bad = bh.BlenderHeadlessBackend(blender_bin=fake_alpha, run_mode="production", registry=reg)
    opts_fail = RenderOptions(
        pack_dir=tmp_path / "pack_fail",
        mouth_center=(16, 16),
        patch_size=(8, 8),
        backend="blender_headless",
        allow_fallback=False,
        run_mode="production",
        registry=reg,
    )
    with pytest.raises(MouthSetRenderError) as exc_info:
        render_mouth_set(req, opts_fail, {"blender_headless": bl_bad})
    fail_rec = exc_info.value.receipt
    assert fail_rec["capabilities"]["blender_headless"]["checks"]["software_version_full"] == "Blender 5.2.6 Alpha"
    assert fail_rec["software_versions_full"]["blender_headless"] == "Blender 5.2.6 Alpha"

    # 3. Successful receipt records both numeric and full version string
    def _png(idx: int) -> bytes:
        img = Image.new("RGBA", (32, 32), (0, 0, 0, 0))
        for x in range(14, 18):
            for y in range(14, 16 + idx * 2):
                img.putpixel((x, y), (140 + idx * 10, 90, 90, 255))
        buf = io.BytesIO()
        img.save(buf, format="PNG")
        return buf.getvalue()

    class _FakeLTS:
        name = "blender_headless"
        run_mode = "production"

        def capabilities(self, request):
            return BackendCapabilities(
                backend=self.name,
                capable=True,
                software_version="5.2.6",
                license_ok=True,
                checks={
                    "run_mode": "production",
                    "test_only": False,
                    "software_version": "5.2.6",
                    "software_version_full": "Blender 5.2.6 LTS",
                },
            )

        def render(self, request):
            out = Path(request.work_dir) / "bl"
            out.mkdir(parents=True, exist_ok=True)
            paths = {}
            for i, s in enumerate(request.shapes):
                p = out / f"{s}.png"
                p.write_bytes(_png(i))
                paths[s] = p
            return MouthSetResult(
                backend=self.name,
                software_version="5.2.6",
                files=paths,
                receipt={
                    "software_version": "5.2.6",
                    "software_version_full": "Blender 5.2.6 LTS",
                    "template_sha256": request.character_sha256,
                },
            )

    opts_ok = RenderOptions(
        pack_dir=tmp_path / "pack_ok",
        mouth_center=(16, 16),
        patch_size=(8, 8),
        backend="blender_headless",
        allow_fallback=False,
        run_mode="production",
        registry=reg,
    )
    outcome = render_mouth_set(req, opts_ok, {"blender_headless": _FakeLTS()})
    assert outcome.receipt["software_versions"]["blender_headless"] == "5.2.6"
    assert outcome.receipt["software_versions_full"]["blender_headless"] == "Blender 5.2.6 LTS"
    assert outcome.receipt["capabilities"]["blender_headless"]["checks"]["software_version_full"] == "Blender 5.2.6 LTS"
