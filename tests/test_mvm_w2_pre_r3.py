"""Red-to-green regression tests for PLAN-v3 architecture lock R3 (C5: registry, test mode, fallback)."""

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
from animepipe.mouthset.backends import cc4_rlpy
from animepipe.mouthset.renderer import MouthSetRenderError, RenderOptions, render_mouth_set


def _make_fake_blender(tmp_path: Path, version_line: str, name: str = "fake_blender") -> Path:
    wrapper = tmp_path / name
    wrapper.write_text(
        f"#!{sys.executable}\n"
        f"import json, sys\n"
        f"if '--version' in sys.argv:\n"
        f"    print({version_line!r})\n"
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


def _make_req(tmp_path: Path, ext: str = ".blend") -> MouthSetRequest:
    char_file = tmp_path / f"template{ext}"
    char_file.write_bytes(b"placeholder-template-bytes")
    sha = hashlib.sha256(char_file.read_bytes()).hexdigest()
    return MouthSetRequest(
        job_id="job_r3",
        character_id="placeholder_a",
        character_ref=char_file,
        character_sha256=sha,
        angle="front",
        shapes=("closed", "open"),
        resolution=(32, 32),
        work_dir=tmp_path / "work",
        license_record={"cc4_edition": "standard", "items": [{"item_id": "i1", "tier": "Standard"}]},
    )


def _registry(
    *,
    blender_status: str = "cleared",
    blender_version: str | None = "5.2.6",
    blender_enabled: bool = True,
    addon_status: str = "cleared",
    addon_version: str | None = "2.4.4",
    addon_enabled: bool = True,
    cc4_status: str = "cleared",
    cc4_version: str | None = "4.5.0",
    cc4_enabled: bool = True,
):
    return parse_component_registry({
        "schema_version": 1,
        "components": [
            {
                "id": "blender",
                "kind": "renderer",
                "version": blender_version,
                "license": "GPL-3.0",
                "weights_license": "not_applicable",
                "license_status": blender_status,
                "rights_record_id": "R-BLENDER" if blender_status == "cleared" else None,
                "install_env": "mvm-blender",
                "enabled": blender_enabled,
            },
            {
                "id": "cc_blender_tools",
                "kind": "plugin",
                "version": addon_version,
                "license": "GPL-3.0",
                "weights_license": "not_applicable",
                "license_status": addon_status,
                "rights_record_id": "R-CC-TOOLS" if addon_status == "cleared" else None,
                "install_env": "mvm-cc-blender-tools",
                "enabled": addon_enabled,
            },
            {
                "id": "cc4_rlpy",
                "kind": "plugin",
                "version": cc4_version,
                "license": "Reallusion",
                "weights_license": "not_applicable",
                "license_status": cc4_status,
                "rights_record_id": "R-CC4" if cc4_status == "cleared" else None,
                "install_env": "mvm-cc4-rlpy",
                "enabled": cc4_enabled,
            },
        ],
    })


def _png_bytes(idx: int) -> bytes:
    img = Image.new("RGBA", (32, 32), (0, 0, 0, 0))
    for x in range(14, 18):
        for y in range(14, 16 + idx * 2):
            img.putpixel((x, y), (140 + idx * 10, 90, 90, 255))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


class _SpyOKBackend:
    def __init__(self, name: str, ver: str, run_mode: str = "production"):
        self.name = name
        self.ver = ver
        self.run_mode = run_mode
        self.render_calls = 0

    def capabilities(self, request: MouthSetRequest) -> BackendCapabilities:
        return BackendCapabilities(
            backend=self.name,
            capable=True,
            software_version=self.ver,
            license_ok=True,
            checks={"run_mode": self.run_mode, "test_only": self.run_mode == "test"},
        )

    def render(self, request: MouthSetRequest) -> MouthSetResult:
        self.render_calls += 1
        out_dir = Path(request.work_dir) / self.name
        out_dir.mkdir(parents=True, exist_ok=True)
        paths = {}
        for i, s in enumerate(request.shapes):
            p = out_dir / f"{s}.png"
            p.write_bytes(_png_bytes(i))
            paths[s] = p
        return MouthSetResult(
            backend=self.name,
            software_version=self.ver,
            files=paths,
            receipt={"software_version": self.ver, "template_sha256": request.character_sha256},
        )


def test_r3_production_requires_cc_blender_tools_in_backend_and_renderer(tmp_path: Path):
    req = _make_req(tmp_path, ".blend")
    fake_526 = _make_fake_blender(tmp_path, "Blender 5.2.6 LTS", "fake_526")
    reg = _registry(
        blender_status="cleared",
        blender_version="5.2.6",
        blender_enabled=True,
        addon_status="unreviewed",
        addon_enabled=False,
        cc4_status="unreviewed",
        cc4_enabled=False,
    )

    bl = bh.BlenderHeadlessBackend(blender_bin=fake_526, run_mode="production", registry=reg)
    caps = bl.capabilities(req)
    assert caps.capable is False
    assert caps.checks["registry"] is False
    assert any("cc_blender_tools" in r for r in caps.reasons)

    spy_bl = _SpyOKBackend("blender_headless", "5.2.6", run_mode="production")
    spy_cc4 = _SpyOKBackend("cc4_rlpy", "4.5.0", run_mode="production")
    opts = RenderOptions(
        pack_dir=tmp_path / "pack",
        mouth_center=(16, 16),
        patch_size=(8, 8),
        backend="blender_headless",
        allow_fallback=False,
        run_mode="production",
        registry=reg,
    )
    with pytest.raises(MouthSetRenderError, match="cc_blender_tools"):
        render_mouth_set(req, opts, {"blender_headless": spy_bl, "cc4_rlpy": spy_cc4})
    assert spy_bl.render_calls == 0


@pytest.mark.parametrize("blocked_id", ["blender", "cc_blender_tools", "cc4_rlpy"])
def test_r3_test_mode_rejects_blocked_registry_entries_in_backends_and_renderer(
    tmp_path: Path, blocked_id: str
):
    reg = _registry(
        blender_status="blocked" if blocked_id == "blender" else "unreviewed",
        blender_enabled=False,
        addon_status="blocked" if blocked_id == "cc_blender_tools" else "unreviewed",
        addon_enabled=False,
        cc4_status="blocked" if blocked_id == "cc4_rlpy" else "unreviewed",
        cc4_enabled=False,
    )

    if blocked_id in ("blender", "cc_blender_tools"):
        req = _make_req(tmp_path, ".blend")
        fake_531 = _make_fake_blender(tmp_path, "Blender 5.3.1", f"fake_531_{blocked_id}")
        bl = bh.BlenderHeadlessBackend(blender_bin=fake_531, run_mode="test", registry=reg)
        caps = bl.capabilities(req)
        assert caps.capable is False
        assert caps.checks["registry"] is False
        assert any("blocked" in r and blocked_id in r for r in caps.reasons)
        with pytest.raises(bh.BlenderBackendError, match="blocked"):
            bl.render(req)

        spy_bl = _SpyOKBackend("blender_headless", "5.3.1", run_mode="test")
        spy_cc4 = _SpyOKBackend("cc4_rlpy", "4.5.0", run_mode="test")
        opts = RenderOptions(
            pack_dir=tmp_path / f"pack_{blocked_id}",
            mouth_center=(16, 16),
            patch_size=(8, 8),
            backend="blender_headless",
            allow_fallback=False,
            run_mode="test",
            registry=reg,
        )
        with pytest.raises(MouthSetRenderError, match="blocked"):
            render_mouth_set(req, opts, {"blender_headless": spy_bl, "cc4_rlpy": spy_cc4})
        assert spy_bl.render_calls == 0
    else:
        req = _make_req(tmp_path, ".ccProject")
        cc4 = cc4_rlpy.CC4RLPyBackend(run_mode="test", registry=reg)
        caps = cc4.capabilities(req)
        assert caps.capable is False
        assert caps.checks["registry_gate"] is False
        assert any("blocked" in r for r in caps.reasons)
        with pytest.raises(cc4_rlpy.CC4Error, match="blocked"):
            cc4.prepare(req)
        with pytest.raises(cc4_rlpy.CC4Error, match="blocked"):
            cc4.render(req)

        spy_bl = _SpyOKBackend("blender_headless", "5.3.1", run_mode="test")
        spy_cc4 = _SpyOKBackend("cc4_rlpy", "4.5.0", run_mode="test")
        opts = RenderOptions(
            pack_dir=tmp_path / "pack_cc4",
            mouth_center=(16, 16),
            patch_size=(8, 8),
            backend="cc4_rlpy",
            allow_fallback=False,
            run_mode="test",
            registry=reg,
        )
        with pytest.raises(MouthSetRenderError, match="blocked"):
            render_mouth_set(req, opts, {"blender_headless": spy_bl, "cc4_rlpy": spy_cc4})
        assert spy_cc4.render_calls == 0


@pytest.mark.parametrize("requested_backend", ["auto", "blender_headless"])
def test_r3_production_registry_failure_does_not_fallback_to_other_backend(
    tmp_path: Path, requested_backend: str
):
    req = _make_req(tmp_path, ".blend")
    # Blender addon is unreviewed, while CC4 is cleared and capable.
    reg = _registry(
        blender_status="cleared",
        blender_version="5.2.6",
        blender_enabled=True,
        addon_status="unreviewed",
        addon_enabled=False,
        cc4_status="cleared",
        cc4_version="4.5.0",
        cc4_enabled=True,
    )
    spy_bl = _SpyOKBackend("blender_headless", "5.2.6", run_mode="production")
    spy_cc4 = _SpyOKBackend("cc4_rlpy", "4.5.0", run_mode="production")
    opts = RenderOptions(
        pack_dir=tmp_path / f"pack_{requested_backend}",
        mouth_center=(16, 16),
        patch_size=(8, 8),
        backend=requested_backend,
        allow_fallback=True,
        run_mode="production",
        registry=reg,
    )
    with pytest.raises(MouthSetRenderError) as exc_info:
        render_mouth_set(req, opts, {"blender_headless": spy_bl, "cc4_rlpy": spy_cc4})
    assert spy_bl.render_calls == 0
    assert spy_cc4.render_calls == 0
    assert exc_info.value.receipt["backend_used"] is None
    assert exc_info.value.receipt["fallbacks"] == []


@pytest.mark.parametrize("requested_backend", ["auto", "blender_headless"])
def test_r3_production_version_rejection_does_not_fallback_to_cc4(
    tmp_path: Path, requested_backend: str
):
    req = _make_req(tmp_path, ".blend")
    reg = _registry(
        blender_status="cleared",
        blender_version="5.2.6",
        blender_enabled=True,
        addon_status="cleared",
        addon_version="2.4.4",
        addon_enabled=True,
        cc4_status="cleared",
        cc4_version="4.5.0",
        cc4_enabled=True,
    )
    fake_531 = _make_fake_blender(tmp_path, "Blender 5.3.1", f"fake_531_{requested_backend}")
    bl = bh.BlenderHeadlessBackend(blender_bin=fake_531, run_mode="production", registry=reg)
    spy_cc4 = _SpyOKBackend("cc4_rlpy", "4.5.0", run_mode="production")
    opts = RenderOptions(
        pack_dir=tmp_path / f"pack_ver_{requested_backend}",
        mouth_center=(16, 16),
        patch_size=(8, 8),
        backend=requested_backend,
        allow_fallback=True,
        run_mode="production",
        registry=reg,
    )
    with pytest.raises(MouthSetRenderError) as exc_info:
        render_mouth_set(req, opts, {"blender_headless": bl, "cc4_rlpy": spy_cc4})
    assert spy_cc4.render_calls == 0
    assert exc_info.value.receipt["backend_used"] is None
    assert exc_info.value.receipt["fallbacks"] == []
