"""Only the dedicated production stop exception stops a run without retry or fallback."""

from __future__ import annotations

from pathlib import Path

import pytest

from animepipe.mouthset.backend_base import BackendCapabilities
from animepipe.mouthset.backends import cc4_rlpy
from animepipe.mouthset.renderer import MouthSetRenderError, render_mouth_set
from test_mvm_w2_pre_r2_late import _CC4, _options, _request


class _Spoofing(_CC4):
    def __init__(self, name: str, error_type):
        super().__init__("production")
        self.name = name
        self.error_type = error_type
        
    def render(self, request):
        self.render_calls += 1
        error = self.error_type("synthetic ordinary failure")
        error.version_rejected_capabilities = BackendCapabilities(
            backend=self.name,
            capable=False,
            reasons=("spoofed version rejection",),
            checks={"version_rejected": True},
        )
        raise error


@pytest.mark.parametrize(
    ("primary", "error_type"),
    [
        ("blender_headless", RuntimeError),
        ("blender_headless", cc4_rlpy.CC4Error),
        ("cc4_rlpy", RuntimeError),
        ("cc4_rlpy", cc4_rlpy.CC4Error),
    ],
    ids=["blender-runtime", "blender-cc4error", "cc4-runtime", "cc4-cc4error"],
)
def test_attribute_spoof_follows_normal_retry_and_fallback(tmp_path: Path, primary: str, error_type):
    other = "cc4_rlpy" if primary == "blender_headless" else "blender_headless"
    first = _Spoofing(primary, error_type)
    second = _CC4("production")
    second.name = other
    outcome = render_mouth_set(
        _request(tmp_path), _options(tmp_path, primary), {primary: first, other: second}
    )
    assert first.render_calls == 2
    assert second.render_calls == 1
    assert outcome.backend_used == other
    assert outcome.receipt["passed"] is True
    assert any(f["from"] == primary and f["to"] == other and f["stage"] == "runtime"
               for f in outcome.receipt["fallbacks"])


@pytest.mark.parametrize("error_type", [RuntimeError, cc4_rlpy.CC4Error], ids=["runtime", "cc4error"])
def test_attribute_spoof_without_fallback_retries_once_then_fails_normally(tmp_path: Path, error_type):
    from dataclasses import replace

    first = _Spoofing("blender_headless", error_type)
    options = replace(_options(tmp_path, "blender_headless"), allow_fallback=False)
    with pytest.raises(MouthSetRenderError) as info:
        render_mouth_set(_request(tmp_path), options, {"blender_headless": first})
    assert first.render_calls == 2
    assert "failed after one retry; fallback disabled" in str(info.value)
