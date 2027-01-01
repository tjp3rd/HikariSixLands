"""The pending receipt records the full reported Blender version."""

from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path

import pytest

from animepipe.mouthset.backend_base import BackendCapabilities, MouthSetRequest
from animepipe.mouthset.backends import blender_headless as bh
from animepipe.mouthset.renderer import MouthSetPending, RenderOptions, render_mouth_set


class _Awaiting(Exception):
    status = "awaiting_attended_cc4_run"


class _PendingCC4:
    name = "cc4_rlpy"
    run_mode = "test"

    def capabilities(self, request):
        return BackendCapabilities(backend=self.name, capable=True, software_version=None, license_ok=True)

    def render(self, request):
        raise _Awaiting()


@pytest.mark.parametrize(
    ("full", "numeric"),
    [("Blender 5.2.6 LTS", "5.2.6"), ("Blender 5.3.1", "5.3.1")],
)
def test_pending_receipt_records_full_blender_version(tmp_path: Path, full: str, numeric: str):
    fake = tmp_path / "fake_blender"
    fake.write_text(
        f"#!{sys.executable}\n"
        "import json, sys\n"
        "if '--version' in sys.argv:\n"
        f"    print({full!r})\n"
        "    sys.exit(0)\n"
        "job = json.loads(open(sys.argv[-1], encoding='utf-8').read())\n"
        "res = {'ok': True, 'shape_keys': ['Jaw_Open', 'V_Open'], 'objects': ['cam_front']}\n"
        "open(job['result_path'], 'w', encoding='utf-8').write(json.dumps(res))\n",
        encoding="utf-8",
    )
    fake.chmod(0o755)
    char = tmp_path / "template.blend"
    char.write_bytes(b"placeholder-template-bytes")
    req = MouthSetRequest(
        job_id="job_pending",
        character_id="placeholder_a",
        character_ref=char,
        character_sha256=hashlib.sha256(char.read_bytes()).hexdigest(),
        angle="front",
        shapes=("closed", "open"),
        resolution=(32, 32),
        work_dir=tmp_path / "work",
        license_record={
            "cc4_edition": "standard",
            "items": [{"item_id": "i1", "tier": "Standard"}],
        },
    )
    options = RenderOptions(
        pack_dir=tmp_path / "pack",
        mouth_center=(16, 16),
        patch_size=(8, 8),
        backend="cc4_rlpy",
        run_mode="test",
    )
    with pytest.raises(MouthSetPending) as info:
        render_mouth_set(req, options, {
            "blender_headless": bh.BlenderHeadlessBackend(blender_bin=fake, run_mode="test"),
            "cc4_rlpy": _PendingCC4(),
        })
    assert info.value.receipt_path is not None
    saved = json.loads(info.value.receipt_path.read_text(encoding="utf-8"))
    assert saved == info.value.receipt
    assert saved["status"] == "pending"
    assert saved["software_versions"]["blender_headless"] == numeric
    assert saved["software_versions_full"]["blender_headless"] == full
