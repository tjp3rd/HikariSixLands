"""Phase 1 red-to-green regression tests for W1-G fix round 2 (4 narrow must-fix items)."""

from __future__ import annotations

import hashlib
import json
import os
import sys
from pathlib import Path

import pytest

from animepipe.lipsync.stem_check import SongSidecarError, store_path
from animepipe.mouthset.backend_base import BackendCapabilities, MouthSetRequest
from animepipe.mouthset.backends import blender_headless as bh
from animepipe.mouthset.backends import cc4_rlpy
from animepipe.mouthset.mapping import DEFAULT_MAPPING
from animepipe.mouthset.renderer import MouthSetError, RenderOptions, render_mouth_set


def _make_req(tmp_path: Path, ext: str = ".blend", *, mapping_file: Path | None = None) -> MouthSetRequest:
    char_file = tmp_path / f"template{ext}"
    char_file.write_bytes(b"placeholder-template")
    sha = hashlib.sha256(char_file.read_bytes()).hexdigest()
    return MouthSetRequest(
        job_id="job_r2_p1",
        character_id="placeholder_a",
        character_ref=char_file,
        character_sha256=sha,
        angle="front",
        shapes=("closed", "open"),
        resolution=(32, 32),
        work_dir=tmp_path / "work",
        license_record={"cc4_edition": "standard", "items": [{"item_id": "i1", "tier": "Standard"}]},
        mapping_file=mapping_file,
    )


def _make_fake_blender(tmp_path: Path, version_str: str = "5.3.1") -> Path:
    wrapper = tmp_path / f"fake_blender_{version_str.replace('.', '_')}"
    wrapper.write_text(
        f"#!{sys.executable}\n"
        f"import json, sys\n"
        f"if '--version' in sys.argv:\n"
        f"    print('Blender {version_str}')\n"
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


@pytest.mark.parametrize("bad_mode", ["Production", "TEST", "", None, 123, True])
def test_renderer_rejects_invalid_run_mode_before_any_backend_runs(tmp_path: Path, bad_mode):
    called = []

    class _SpyBackend:
        def __init__(self, name: str):
            self.name = name

        def capabilities(self, request):
            called.append(("capabilities", self.name))
            return BackendCapabilities(backend=self.name, capable=True, software_version="1.0", license_ok=True)

        def render(self, request):
            called.append(("render", self.name))
            raise AssertionError("backend must not run")

    req = _make_req(tmp_path, ".blend")
    opts = RenderOptions(
        pack_dir=tmp_path / "pack",
        mouth_center=(16, 16),
        patch_size=(8, 8),
        run_mode=bad_mode,
    )
    backends = {
        "blender_headless": _SpyBackend("blender_headless"),
        "cc4_rlpy": _SpyBackend("cc4_rlpy"),
    }
    with pytest.raises(MouthSetError, match="run_mode"):
        render_mouth_set(req, opts, backends)
    assert called == []


def test_production_renderer_rejects_test_mode_backend_before_any_backend_runs(tmp_path: Path):
    req = _make_req(tmp_path, ".blend")
    test_blender = bh.BlenderHeadlessBackend(blender_bin=_make_fake_blender(tmp_path, "5.3.1"), run_mode="test")
    prod_cc4 = cc4_rlpy.CC4RLPyBackend(run_mode="production")

    prod_opts = RenderOptions(
        pack_dir=tmp_path / "pack",
        mouth_center=(16, 16),
        patch_size=(8, 8),
        run_mode="production",
    )
    with pytest.raises(MouthSetError, match="run_mode mismatch"):
        render_mouth_set(req, prod_opts, {"blender_headless": test_blender, "cc4_rlpy": prod_cc4})
    assert not (tmp_path / "pack").exists()


def test_cc4_prepare_is_gated_by_registry_in_production_mode(tmp_path: Path):
    req = _make_req(tmp_path, ".ccProject")
    backend = cc4_rlpy.CC4RLPyBackend()
    assert backend.run_mode == "production"
    with pytest.raises(cc4_rlpy.CC4Error, match="registry:"):
        backend.prepare(req)
    assert not req.work_dir.exists()


def test_stem_check_store_path_rejects_dotdot_and_symlinked_subdirs(tmp_path: Path):
    base = tmp_path / "project"
    base.mkdir()
    outside = tmp_path / "outside.wav"
    outside.write_bytes(b"RIFF")

    with pytest.raises(SongSidecarError, match="parent traversal"):
        store_path(outside, base, "master_audio.path")

    if os.name == "posix":
        real_dir = tmp_path / "real_audio"
        real_dir.mkdir()
        real_file = real_dir / "track.wav"
        real_file.write_bytes(b"RIFF")
        link_dir = base / "audio_link"
        link_dir.symlink_to(real_dir)
        with pytest.raises(SongSidecarError, match="symbolic link"):
            store_path(link_dir / "track.wav", base, "master_audio.path")

        real_sub = base / "audio"
        real_sub.mkdir()
        ok_file = real_sub / "master.wav"
        ok_file.write_bytes(b"RIFF")
        assert store_path(ok_file, base, "master_audio.path") == "audio/master.wav"


def test_blender_capabilities_handles_empty_blender_headless_block_without_keyerror(tmp_path: Path):
    doc = json.loads(json.dumps(DEFAULT_MAPPING))
    doc["shapes"]["closed"]["blender_headless"] = {}
    map_path = tmp_path / "mapping.json"
    map_path.write_text(json.dumps(doc), encoding="utf-8")

    req = _make_req(tmp_path, ".blend", mapping_file=map_path)
    fake_bl = _make_fake_blender(tmp_path, "5.3.1")
    backend = bh.BlenderHeadlessBackend(blender_bin=fake_bl, run_mode="test")
    caps = backend.capabilities(req)
    assert caps.checks["mapping"] is True
    assert caps.checks["shape_keys"] is True
