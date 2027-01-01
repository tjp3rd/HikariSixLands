"""Late production version rejection must stop without retry or fallback."""

from __future__ import annotations

import hashlib
import io
import json
import sys
from pathlib import Path

import pytest
from PIL import Image

from animepipe.lipsync.component_registry import parse_component_registry
from animepipe.mouthset.backend_base import BackendCapabilities, MouthSetRequest, MouthSetResult
from animepipe.mouthset.backends import blender_headless as bh
from animepipe.mouthset.renderer import MouthSetRenderError, RenderOptions, render_mouth_set


def _component(cid: str, kind: str, version: str | None, status: str = "cleared", enabled: bool = True) -> dict:
    return {
        "id": cid,
        "kind": kind,
        "version": version,
        "license": "placeholder",
        "weights_license": "not_applicable",
        "license_status": status,
        "rights_record_id": f"R-{cid}" if status == "cleared" else None,
        "install_env": f"mvm-{cid.replace('_', '-')}",
        "enabled": enabled,
    }


def _registry(*blocked: str):
    return parse_component_registry({
        "schema_version": 1,
        "components": [
            _component(
                cid,
                kind,
                None if cid in blocked else version,
                "blocked" if cid in blocked else "cleared",
                cid not in blocked,
            )
            for cid, kind, version in (
                ("blender", "renderer", "5.2.6"),
                ("cc_blender_tools", "plugin", "2.4.4"),
                ("cc4_rlpy", "plugin", "4.5.0"),
            )
        ],
    })


def _fake_blender(tmp_path: Path, first: str = "Blender 5.2.6 LTS", later: str | None = None) -> Path:
    switch = tmp_path / "render_started"
    wrapper = tmp_path / "fake_blender"
    wrapper.write_text(
        f"#!{sys.executable}\n"
        "import json, os, sys\n"
        f"switch = {str(switch)!r}\n"
        "if '--version' in sys.argv:\n"
        f"    if os.path.exists(switch) and {later is not None!r}:\n"
        f"        print({later!r})\n"
        "    else:\n"
        f"        print({first!r})\n"
        "    sys.exit(0)\n"
        "job = json.loads(open(sys.argv[-1], encoding='utf-8').read())\n"
        "if job['mode'] == 'render':\n"
        f"    open({str(tmp_path / 'render_jobs')!r}, 'a', encoding='utf-8').write('render\\n')\n"
        "    sys.exit(1)\n"
        "res = {'ok': True, 'shape_keys': ['Jaw_Open', 'V_Open'], 'objects': ['cam_front']}\n"
        "open(job['result_path'], 'w', encoding='utf-8').write(json.dumps(res))\n",
        encoding="utf-8",
    )
    wrapper.chmod(0o755)
    return wrapper


def _request(tmp_path: Path) -> MouthSetRequest:
    char = tmp_path / "template.blend"
    char.write_bytes(b"placeholder-template-bytes")
    return MouthSetRequest(
        job_id="job_late",
        character_id="placeholder_a",
        character_ref=char,
        character_sha256=hashlib.sha256(char.read_bytes()).hexdigest(),
        angle="front",
        shapes=("closed", "open"),
        resolution=(32, 32),
        work_dir=tmp_path / "work",
        license_record={
            "cc4_edition": "standard",
            "license_ref": "R-TEST",
            "items": [{"item_id": "i1", "tier": "Standard"}],
        },
    )


class _SwitchingBlender(bh.BlenderHeadlessBackend):
    """Changes the reported version, or the registry, just before rendering."""

    def __init__(self, tmp_path: Path, mode: str, first: str, later: str | None, change_registry=None):
        super().__init__(
            blender_bin=_fake_blender(tmp_path, first, later),
            run_mode=mode,
            registry=_registry() if mode == "production" else None,
        )
        self.tmp_path = tmp_path
        self.change_registry = change_registry
        self.render_calls = 0
        self.initial = []

    def capabilities(self, request):
        caps = super().capabilities(request)
        self.initial.append(caps)
        return caps

    def render(self, request):
        self.render_calls += 1
        (self.tmp_path / "render_started").write_text("1", encoding="utf-8")
        if self.change_registry is not None:
            self.registry = self.change_registry
        return super().render(request)


class _CC4:
    name = "cc4_rlpy"

    def __init__(self, mode: str, fail: bool = False):
        self.run_mode = mode
        self.fail = fail
        self.render_calls = 0

    def capabilities(self, request):
        return BackendCapabilities(
            backend=self.name, capable=True, software_version="4.5.0", license_ok=True
        )

    def render(self, request):
        self.render_calls += 1
        if self.fail:
            raise RuntimeError("synthetic CC4 runtime failure")
        out = Path(request.work_dir) / "cc4"
        out.mkdir(parents=True, exist_ok=True)
        files = {}
        for i, shape in enumerate(request.shapes):
            img = Image.new("RGBA", (32, 32), (0, 0, 0, 0))
            for x in range(14, 18):
                for y in range(14, 16 + i * 2):
                    img.putpixel((x, y), (140 + i * 10, 90, 90, 255))
            buf = io.BytesIO()
            img.save(buf, format="PNG")
            path = out / f"{shape}.png"
            path.write_bytes(buf.getvalue())
            files[shape] = path
        return MouthSetResult(
            backend=self.name,
            files=files,
            software_version="4.5.0",
            receipt={"template_sha256": request.character_sha256},
        )


def _options(tmp_path: Path, backend: str, mode: str = "production") -> RenderOptions:
    return RenderOptions(
        pack_dir=tmp_path / "pack",
        mouth_center=(16, 16),
        patch_size=(8, 8),
        backend=backend,
        allow_fallback=True,
        run_mode=mode,
        registry=_registry() if mode == "production" else None,
    )


def _assert_stopped(tmp_path: Path, exc: MouthSetRenderError, backend: str, reason: str) -> dict:
    assert exc.receipt_path is not None and exc.receipt_path.is_file()
    saved = json.loads(exc.receipt_path.read_text(encoding="utf-8"))
    assert saved == exc.receipt
    assert saved["passed"] is False
    assert saved["run_mode"] == "production"
    assert saved["backend_used"] is None
    assert reason in json.dumps(saved["errors"])
    assert not (tmp_path / "render_jobs").exists()
    written = [
        p.relative_to(tmp_path / "pack").as_posix()
        for p in (tmp_path / "pack").rglob("*")
        if p.is_file()
    ]
    assert written
    assert all(p.startswith("receipts/") for p in written), written
    assert saved["outputs"] == []
    attempts = [a for a in saved["attempts"] if a["backend"] == backend]
    assert len(attempts) == 1
    assert attempts[0]["ok"] is False
    assert reason in attempts[0]["reason"]
    return saved


@pytest.mark.parametrize("backend", ["auto", "blender_headless"])
def test_late_production_version_rejection_stops_without_retry_or_cc4(tmp_path: Path, backend: str):
    bl = _SwitchingBlender(tmp_path, "production", "Blender 5.2.6 LTS", "Blender 5.3.1")
    cc4 = _CC4("production")
    with pytest.raises(MouthSetRenderError) as info:
        render_mouth_set(
            _request(tmp_path), _options(tmp_path, backend),
            {"blender_headless": bl, "cc4_rlpy": cc4},
        )
    assert bl.initial[0].capable is True
    assert bl.initial[0].checks["software_version_full"] == "Blender 5.2.6 LTS"
    assert bl.render_calls == 1
    assert cc4.render_calls == 0
    saved = _assert_stopped(tmp_path, info.value, "blender_headless", "Blender 5.3.1")
    assert saved["fallbacks"] == []
    assert saved["capabilities"]["blender_headless"]["capable"] is False
    assert saved["capabilities"]["blender_headless"]["checks"]["version_rejected"] is True
    assert saved["software_versions_full"]["blender_headless"] == "Blender 5.3.1"


def test_late_production_version_rejection_in_fallback_backend_stops_without_retry(tmp_path: Path):
    bl = _SwitchingBlender(tmp_path, "production", "Blender 5.2.6 LTS", "Blender 5.3.1")
    cc4 = _CC4("production", fail=True)
    with pytest.raises(MouthSetRenderError) as info:
        render_mouth_set(
            _request(tmp_path), _options(tmp_path, "cc4_rlpy"),
            {"blender_headless": bl, "cc4_rlpy": cc4},
        )
    assert cc4.render_calls == 2
    assert bl.render_calls == 1
    _assert_stopped(tmp_path, info.value, "blender_headless", "Blender 5.3.1")


@pytest.mark.parametrize("backend", ["auto", "blender_headless"])
def test_late_test_mode_unsupported_version_keeps_test_fallback_and_marks_output(tmp_path: Path, backend: str):
    bl = _SwitchingBlender(tmp_path, "test", "Blender 5.3.1", "Blender 5.4.0")
    cc4 = _CC4("test")
    outcome = render_mouth_set(
        _request(tmp_path), _options(tmp_path, backend, "test"),
        {"blender_headless": bl, "cc4_rlpy": cc4},
    )
    assert bl.render_calls == 2
    assert cc4.render_calls == 1
    assert not (tmp_path / "render_jobs").exists()
    assert outcome.backend_used == "cc4_rlpy"
    assert outcome.receipt["run_mode"] == "test"
    assert outcome.receipt["test_only"] is True
    assert any("Blender 5.4.0" in a.get("reason", "") for a in outcome.receipt["attempts"])
