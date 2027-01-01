"""Late production registry rejection must stop without retry or fallback."""

from __future__ import annotations

import hashlib
import json
from dataclasses import replace
from pathlib import Path

import pytest

from animepipe.lipsync.component_registry import parse_component_registry
from animepipe.mouthset.backends import blender_headless as bh
from animepipe.mouthset.backends import cc4_rlpy
from animepipe.mouthset.renderer import MouthSetRenderError, RenderOptions, render_mouth_set
from test_mvm_w2_pre_r2_late import _CC4, _component, _fake_blender, _registry, _request


REASONS = {
    "blocked": "its license status is blocked",
    "disabled": "it is disabled",
    "unreviewed": "its license status is unreviewed",
    "unpinned": "license_status 'cleared' requires a pinned version",
    "no_rights": "license_status 'cleared' requires a non-empty rights_record_id",
    "missing": "not present in the component registry",
}


def _doc(cid: str | None = None, state: str = "blocked") -> dict:
    components = [
        _component("blender", "renderer", "5.2.6"),
        _component("cc_blender_tools", "plugin", "2.4.4"),
        _component("cc4_rlpy", "plugin", "4.5.0"),
    ]
    if cid is not None:
        comp = next(c for c in components if c["id"] == cid)
        if state == "blocked":
            comp.update(license_status="blocked", enabled=False)
        elif state == "disabled":
            comp.update(enabled=False)
        elif state == "unreviewed":
            comp.update(license_status="unreviewed", rights_record_id=None, enabled=False)
        elif state == "unpinned":
            comp.update(version=None)
        elif state == "no_rights":
            comp.update(rights_record_id=None)
        elif state == "missing":
            components.remove(comp)
        else:
            raise AssertionError(state)
    return {"schema_version": 1, "components": components}


def _write(path: Path, doc: dict) -> None:
    path.write_text(json.dumps(doc), encoding="utf-8")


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


class _Blender(bh.BlenderHeadlessBackend):
    def __init__(self, tmp_path: Path, changed: dict | None = None, mode: str = "production"):
        self.registry_path = tmp_path / "blender_registry.json"
        _write(self.registry_path, _doc())
        super().__init__(blender_bin=_fake_blender(tmp_path), run_mode=mode, registry=self.registry_path)
        self.changed = changed
        self.render_calls = 0
        self.checked = []

    def capabilities(self, request):
        caps = super().capabilities(request)
        self.checked.append(caps)
        return caps

    def render(self, request):
        self.render_calls += 1
        if self.changed is not None:
            _write(self.registry_path, self.changed)
        return super().render(request)


def _assert_no_outputs(tmp_path: Path) -> None:
    assert not (tmp_path / "render_jobs").exists()
    work = tmp_path / "work"
    if work.exists():
        assert list(work.rglob("blender_job_render.json")) == []
        assert list(work.rglob("mouth_job.json")) == []
    pack = tmp_path / "pack"
    written = [p.relative_to(pack).as_posix() for p in pack.rglob("*") if p.is_file()]
    assert written and all(p.startswith("receipts/") for p in written), written


def _assert_receipt(tmp_path, exc, backend, cid, state) -> dict:
    saved = json.loads(exc.receipt_path.read_text(encoding="utf-8"))
    assert saved == exc.receipt
    assert saved["passed"] is False
    assert saved["backend_used"] is None
    assert saved["run_mode"] == "production"
    assert saved["outputs"] == []
    errors = " ".join(saved["errors"])
    assert cid in errors and REASONS[state] in errors, errors
    own = [a for a in saved["attempts"] if a["backend"] == backend]
    assert len(own) == 1
    assert own[0]["ok"] is False
    assert cid in own[0]["reason"] and REASONS[state] in own[0]["reason"]
    assert saved["capabilities"][backend]["capable"] is False
    _assert_no_outputs(tmp_path)
    return saved


@pytest.mark.parametrize(
    ("backend", "cid", "state"),
    [
        ("auto", "blender", "blocked"),
        ("auto", "cc_blender_tools", "blocked"),
        ("blender_headless", "blender", "blocked"),
        ("blender_headless", "cc_blender_tools", "blocked"),
        ("fallback", "blender", "blocked"),
        ("fallback", "cc_blender_tools", "blocked"),
        ("auto", "blender", "disabled"),
        ("auto", "cc_blender_tools", "unreviewed"),
        ("auto", "blender", "unpinned"),
        ("auto", "blender", "no_rights"),
        ("auto", "cc_blender_tools", "missing"),
    ],
)
def test_late_blender_registry_rejection_stops_production(tmp_path: Path, backend: str, cid: str, state: str):
    bl = _Blender(tmp_path, _doc(cid, state))
    fallback = backend == "fallback"
    cc4 = _CC4("production", fail=fallback)
    requested = "cc4_rlpy" if fallback else backend
    with pytest.raises(MouthSetRenderError) as info:
        render_mouth_set(
            _request(tmp_path),
            _options(tmp_path, requested),
            {"blender_headless": bl, "cc4_rlpy": cc4},
        )
    assert bl.checked[0].capable is True
    assert bl.render_calls == 1
    assert cc4.render_calls == (2 if fallback else 0)
    saved = _assert_receipt(tmp_path, info.value, "blender_headless", cid, state)
    if fallback:
        assert [(f["from"], f["to"]) for f in saved["fallbacks"]] == [("cc4_rlpy", "blender_headless")]
    else:
        assert saved["fallbacks"] == []
        assert [a["backend"] for a in saved["attempts"]] == ["blender_headless"]


def _cc4_request(tmp_path: Path):
    req = _request(tmp_path)
    char = tmp_path / "character.ccProject"
    char.write_bytes(b"placeholder-cc4-character")
    return replace(req, character_ref=char, character_sha256=hashlib.sha256(char.read_bytes()).hexdigest())


class _RealCC4(cc4_rlpy.CC4RLPyBackend):
    def __init__(self, tmp_path: Path, changed: dict | None, mode: str = "production", initial: dict | None = None):
        self.registry_path = tmp_path / "cc4_registry.json"
        _write(self.registry_path, initial if initial is not None else _doc())
        super().__init__(run_mode=mode, registry=self.registry_path)
        self.changed = changed
        self.render_calls = 0
        self.checked = []

    def capabilities(self, request):
        caps = super().capabilities(request)
        self.checked.append(caps)
        return caps

    def render(self, request):
        self.render_calls += 1
        if self.changed is not None:
            _write(self.registry_path, self.changed)
        return super().render(request)


@pytest.mark.parametrize("state", ["blocked", "disabled", "unreviewed"])
def test_late_cc4_registry_rejection_stops_production(tmp_path: Path, state: str):
    cc4 = _RealCC4(tmp_path, _doc("cc4_rlpy", state))
    bl = _Blender(tmp_path)
    with pytest.raises(MouthSetRenderError) as info:
        render_mouth_set(
            _cc4_request(tmp_path),
            _options(tmp_path, "cc4_rlpy"),
            {"blender_headless": bl, "cc4_rlpy": cc4},
        )
    assert cc4.checked[0].capable is True
    assert cc4.render_calls == 1
    assert bl.render_calls == 0
    saved = _assert_receipt(tmp_path, info.value, "cc4_rlpy", "cc4_rlpy", state)
    assert saved["fallbacks"] == []
    assert [a["backend"] for a in saved["attempts"]] == ["cc4_rlpy"]


@pytest.mark.parametrize("cid", ["blender", "cc_blender_tools", "cc4_rlpy"])
def test_late_test_mode_blocked_component_is_rejected(tmp_path: Path, cid: str):
    if cid == "cc4_rlpy":
        req = _cc4_request(tmp_path)
        blocked = _RealCC4(tmp_path, _doc(cid, "blocked"), mode="test")
        backends: dict = {"cc4_rlpy": blocked}
        requested = "cc4_rlpy"
    else:
        req = _request(tmp_path)
        blocked = _Blender(tmp_path, _doc(cid, "blocked"), mode="test")
        backends = {"blender_headless": blocked}
        requested = "blender_headless"
    with pytest.raises(MouthSetRenderError) as info:
        render_mouth_set(req, _options(tmp_path, requested, "test"), backends)
    assert blocked.checked[0].capable is True
    assert blocked.render_calls == 2
    assert info.value.receipt["passed"] is False
    assert info.value.receipt["test_only"] is True
    assert any(cid in a["reason"] and "blocked" in a["reason"] for a in info.value.receipt["attempts"])
    _assert_no_outputs(tmp_path)


@pytest.mark.parametrize("name", ["blender_headless", "cc4_rlpy"])
def test_test_mode_still_allows_unreviewed_components(tmp_path: Path, name: str):
    if name == "blender_headless":
        doc = _doc("blender", "unreviewed")
        bl = _Blender(tmp_path, mode="test")
        _write(bl.registry_path, doc)
        fake = _fake_blender(tmp_path, "Blender 5.3.1")
        backend = bh.BlenderHeadlessBackend(
            blender_bin=fake, run_mode="test", registry=parse_component_registry(doc)
        )
        caps = backend.capabilities(_request(tmp_path))
        assert caps.capable is True
        assert caps.checks["registry"] == "bypassed_test_mode"
        return
    cc4 = _RealCC4(tmp_path, None, mode="test", initial=_doc("cc4_rlpy", "unreviewed"))
    with pytest.raises(cc4_rlpy.CC4AwaitingRun):
        cc4.render(_cc4_request(tmp_path))
