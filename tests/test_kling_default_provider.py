"""Behavioral tests for Kling as the default video SkinProvider.

Offline and $0: no network calls and no paid provider traffic.
"""

from __future__ import annotations

import json
import socket
from pathlib import Path

import pytest

from animepipe.cli import _build_skin_provider
from animepipe.contract.scaffold import build_shot_contract
from animepipe.contract.validation_gate import ValidationGate
from animepipe.ops.project_config import ProjectConfig
from animepipe.skinning.fallback_ladder import select_fallback_rung, triage_or_fallback
from animepipe.skinning.ingest import (
    DEFAULT_PROVIDER,
    default_provider_for_omitted,
    resolve_provider,
)
from animepipe.skinning.kling_provider import KlingProvider
from animepipe.skinning.provider import GrokImagineProvider
from animepipe.skinning.provider_router import RoutingRequest, select_skin_provider
from animepipe.skinning.registry import get_skin_provider

ROOT = Path(__file__).resolve().parents[1]
FIXTURE_BRIDGE = ROOT / "tests" / "fixtures" / "synthetic_3shot" / "shot_02_bridge.json"


@pytest.fixture(autouse=True)
def _no_network(monkeypatch):
    def _blocked(*args, **kwargs):
        raise AssertionError("network access attempted during offline test")

    monkeypatch.setattr(socket, "socket", _blocked)
    monkeypatch.setattr(socket, "create_connection", _blocked)


def _blueprint_contract(**bp) -> dict:
    contract = {
        "shot_id": "syn_default",
        "route": "BlueprintRoute",
        "duration_s": 4.0,
        "resolution": {"width": 1920, "height": 1080},
        "cadence": "on_2s",
        "screen_direction": "neutral",
        "transition": "cut",
        "asset_pack": "asset_pack",
        "seed": 1,
        "post": {
            "strip_ai_audio": True,
            "dedup_frames": False,
            "hit_stop": None,
            "impact_flash": None,
            "camera_shake": None,
            "upscale": "none",
            "grade": "elden_dark_fantasy",
            "loudnorm": False,
        },
        "budget": {"allow_paid": False, "max_cost_usd": 0, "estimated_cost_usd": 0},
        "blueprint": {
            "execution_mode": "manual_handoff",
            "prompt": "Synthetic placeholder.",
            **bp,
        },
    }
    return contract


def test_default_provider_constant_is_kling():
    assert DEFAULT_PROVIDER == "kling"
    assert ProjectConfig().skin_provider == "kling"
    assert ProjectConfig().allow_paid is False
    assert ProjectConfig().budget_usd_cap == 0.0


def test_omitted_provider_defaults_to_kling_unless_grok_only_mode():
    assert default_provider_for_omitted({}) == "kling"
    assert default_provider_for_omitted({"control_mode": "start_end_frame"}) == "kling"
    assert default_provider_for_omitted({"control_mode": "ref_image"}) == "kling"
    assert default_provider_for_omitted({"control_mode": "image_to_video"}) == "grok_imagine"
    assert default_provider_for_omitted({"control_mode": "pinned_keyframes"}) == "grok_imagine"
    assert resolve_provider({}) == "kling"
    assert resolve_provider({"blueprint": {"control_mode": "image_to_video"}}) == "grok_imagine"
    assert resolve_provider({"blueprint": {"provider": "grok_imagine", "control_mode": "image_to_video"}}) == "grok_imagine"
    assert resolve_provider({"blueprint": {"provider": "kling", "control_mode": "start_end_frame"}}) == "kling"
    assert resolve_provider({"blueprint": {"provider": "seedance", "control_mode": "text_to_video"}}) == "seedance"
    assert resolve_provider({"skinning": {"provider": "runway"}, "blueprint": {}}) == "runway"


def test_explicit_provider_is_kept_even_with_foreign_looking_mode():
    assert resolve_provider({"blueprint": {"provider": "kling", "control_mode": "image_to_video"}}) == "kling"
    provider = _build_skin_provider(
        {"blueprint": {"provider": "grok_imagine", "execution_mode": "manual_handoff"}}
    )
    assert isinstance(provider, GrokImagineProvider)


def test_cli_omitted_provider_uses_shared_rule():
    kling = _build_skin_provider({"blueprint": {"execution_mode": "manual_handoff"}})
    grok = _build_skin_provider(
        {"blueprint": {"control_mode": "pinned_keyframes", "execution_mode": "manual_handoff"}}
    )
    named = _build_skin_provider(
        {"blueprint": {"provider": "kling", "control_mode": "start_end_frame", "execution_mode": "manual_handoff"}}
    )
    assert isinstance(kling, KlingProvider)
    assert isinstance(grok, GrokImagineProvider)
    assert isinstance(named, KlingProvider)


def test_validation_gate_omitted_provider_backward_compat_and_kling_default():
    gate = ValidationGate()
    grok_legacy = _blueprint_contract(control_mode="image_to_video", image="hero.png")
    grok_legacy["blueprint"].pop("provider", None)
    omitted = gate.validate_shot_contract(grok_legacy)
    assert any("provider" in e and "required" in e for e in omitted.errors)
    assert resolve_provider(grok_legacy) == "grok_imagine"

    grok_named = _blueprint_contract(
        provider="grok_imagine", control_mode="image_to_video", image="hero.png", last_frame="end.png"
    )
    grok_result = gate.validate_shot_contract(grok_named)
    assert any("image_to_video rejects non-empty blueprint.last_frame" in e for e in grok_result.errors)

    kling_named = _blueprint_contract(provider="kling", control_mode="start_end_frame")
    kling_result = gate.validate_shot_contract(kling_named)
    assert kling_result.passed, kling_result.errors

    short_kling = _blueprint_contract(provider="kling", control_mode="start_end_frame")
    short_kling["duration_s"] = 2.0
    short_result = gate.validate_shot_contract(short_kling)
    assert any("kling_guard" in e for e in short_result.errors)

    omitted_kling_mode = _blueprint_contract(control_mode="start_end_frame")
    omitted_kling_mode["blueprint"].pop("provider", None)
    omitted_kling_mode["duration_s"] = 2.0
    assert resolve_provider(omitted_kling_mode) == "kling"


def test_fallback_and_triage_use_shared_omitted_provider_rule():
    grok_legacy = {
        "shot_id": "legacy",
        "route": "BlueprintRoute",
        "duration_s": 4.0,
        "blueprint": {"control_mode": "pinned_keyframes"},
    }
    updated, _ = select_fallback_rung(grok_legacy)
    assert updated["blueprint"]["provider"] == "grok_imagine"

    kling_default = {
        "shot_id": "fresh",
        "route": "BlueprintRoute",
        "duration_s": 4.0,
        "blueprint": {"control_mode": "start_end_frame"},
    }
    updated_k, _ = select_fallback_rung(kling_default)
    assert updated_k["blueprint"]["provider"] == "kling"

    _, audit = triage_or_fallback(kling_default, "preroll_lint failed")
    assert audit["provider"] == "kling"


def test_scaffold_blueprint_defaults_to_kling_manual_handoff():
    contract = build_shot_contract("shot_new", "BlueprintRoute")
    assert contract["blueprint"]["provider"] == "kling"
    assert contract["blueprint"]["control_mode"] == "start_end_frame"
    assert contract["blueprint"]["execution_mode"] == "manual_handoff"
    assert contract["duration_s"] == 3.0
    assert contract["budget"]["allow_paid"] is False
    gate = ValidationGate()
    result = gate.validate_shot_contract(contract)
    assert result.passed, result.errors


def test_router_blueprint_defaults_to_kling_hero_frame_stays_grok():
    blueprint = select_skin_provider(
        RoutingRequest(
            route_kind="blueprint",
            needs_control_pass=False,
            duration_s=4.0,
            width=1920,
            height=1080,
        )
    )
    hero = select_skin_provider(
        RoutingRequest(
            route_kind="hero_frame",
            needs_control_pass=False,
            duration_s=4.0,
            width=1920,
            height=1080,
        )
    )
    assert blueprint.provider_id == "kling"
    assert blueprint.mode == "manual_handoff"
    assert hero.provider_id == "grok_imagine"
    assert hero.mode == "manual_handoff"


def test_synthetic_fixture_keeps_explicit_grok_imagine():
    doc = json.loads(FIXTURE_BRIDGE.read_text(encoding="utf-8"))
    assert doc["blueprint"]["provider"] == "grok_imagine"
    assert resolve_provider(doc) == "grok_imagine"


def test_paid_gates_stay_closed_for_default_kling():
    with pytest.raises(PermissionError):
        get_skin_provider("kling", execution_mode="api_live", allow_paid=False)
    with pytest.raises(PermissionError):
        get_skin_provider("kling", paid=True)
    provider = get_skin_provider("kling")
    assert isinstance(provider, KlingProvider)
