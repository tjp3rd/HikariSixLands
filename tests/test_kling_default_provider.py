"""Behavioral tests for Kling as the default video SkinProvider.

Offline and $0: no network calls and no paid provider traffic.
"""

from __future__ import annotations

import json
import socket
from pathlib import Path

import pytest

from animepipe.adapter.brief_intake import compile_brief_to_shot_contract, validate_brief_request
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
from animepipe.skinning.prompt_compiler import compile_structured_prompt
from animepipe.skinning.provider import GrokImagineProvider
from animepipe.skinning.provider_router import RoutingRequest, select_skin_provider
from animepipe.skinning.registry import get_skin_provider

ROOT = Path(__file__).resolve().parents[1]
FIXTURE_DIR = ROOT / "tests" / "fixtures" / "synthetic_3shot"
FIXTURE_SHOTS = (
    FIXTURE_DIR / "shot_01_dialogue.json",
    FIXTURE_DIR / "shot_02_bridge.json",
    FIXTURE_DIR / "shot_03_hold.json",
)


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
    assert omitted.passed, omitted.errors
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
    assert resolve_provider(omitted_kling_mode) == "grok_imagine"
    omitted_short = gate.validate_shot_contract(omitted_kling_mode)
    assert omitted_short.passed is False
    assert any("start_end_frame" in e and "image_to_video" in e for e in omitted_short.errors)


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


def test_fallback_rejects_short_kling_mode_with_omitted_provider():
    contract = {
        "shot_id": "short_kling_mode",
        "route": "BlueprintRoute",
        "duration_s": 1.0,
        "blueprint": {"control_mode": "start_end_frame"},
    }
    with pytest.raises(ValueError, match="start_end_frame"):
        select_fallback_rung(contract)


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
    docs = [json.loads(path.read_text(encoding="utf-8")) for path in FIXTURE_SHOTS]
    assert [doc["shot_id"] for doc in docs] == [
        "syn_shot_01_dialogue",
        "syn_shot_02_bridge",
        "syn_shot_03_hold",
    ]
    assert docs[0]["route"] == "PuppetRoute"
    assert docs[2]["route"] == "PuppetRoute"
    assert docs[1]["blueprint"]["provider"] == "grok_imagine"
    assert resolve_provider(docs[1]) == "grok_imagine"
    gate = ValidationGate()
    for doc in docs:
        result = gate.validate_shot_contract(doc)
        assert result.passed, result.errors


def test_short_blueprint_router_request_is_not_kling():
    decision = select_skin_provider(
        RoutingRequest(
            route_kind="blueprint",
            needs_control_pass=False,
            duration_s=1.5,
            width=1920,
            height=1080,
        )
    )
    assert decision.provider_id != "kling"
    assert decision.provider_id == "grok_imagine"


def test_legacy_one_second_bridge_without_provider_validates_and_compiles():
    contract = _blueprint_contract(
        control_mode="image_to_video",
        image="hero.png",
        gap_bridge_s=1.0,
    )
    contract["duration_s"] = 1.0
    contract["blueprint"].pop("provider", None)
    assert resolve_provider(contract) == "grok_imagine"
    gate = ValidationGate()
    result = gate.validate_shot_contract(contract)
    assert result.passed, result.errors
    provider = _build_skin_provider(contract)
    assert isinstance(provider, GrokImagineProvider)
    spec = provider.compile_handoff_spec(contract)
    assert spec["provider"] == "grok_imagine"
    assert spec["execution_mode"] == "manual_handoff"
    assert spec["cost_usd"] == 0.0


def test_three_second_kling_bridge_validates_and_compiles():
    contract = _blueprint_contract(
        provider="kling",
        control_mode="start_end_frame",
        gap_bridge_s=1.0,
        image="frames/start.png",
        last_frame="frames/end.png",
        prompt="Hero A strides across stone bridge carrying crimson spear",
        model="kling-4.0",
    )
    contract["duration_s"] = 3.0
    contract["camera_continuity_mode"] = "continuous_single_take"
    contract["allow_fog"] = False
    contract["audio_mode"] = "diegetic_foley_only"
    contract["native_audio_post_policy"] = "strip_after_sync"
    gate = ValidationGate()
    result = gate.validate_shot_contract(contract)
    assert result.passed, result.errors
    provider = _build_skin_provider(contract)
    assert isinstance(provider, KlingProvider)
    spec = provider.compile_handoff_spec(contract)
    assert spec["provider"] == "kling"
    assert spec["cost_usd"] == 0.0
    assert spec["gap_bridge_s"] == 1.0
    assert spec["duration_s"] == 1.0
    payload, _lint = provider.build_kling_request_payload(
        contract,
        asset_pack={
            "pack_id": "hero_a",
            "medium": "2d_anime",
            "angles": {"front": "angles/front.png"},
            "expressions": {"neutral": "expr/neutral.png"},
            "props": {"spear": "props/spear.png"},
            "deltas": {},
            "kinetic_signature": {
                "weight_class": "heavy",
                "stance_geometry": "low grounded spear guard",
                "attack_profile": "deliberate forward thrust",
                "forbidden_motion_primitives": ["acrobatic flips"],
            },
            "acoustic_signature": {
                "pitch_register": "low metallic",
                "signature_foley": ["iron boots on wet stone"],
                "breath_effort_profile": "measured exhale",
            },
            "signature_props": ["crimson spear"],
            "anti_mutation_guards": ["single straight spear shaft only"],
        },
    )
    assert payload["duration"] == 3.0


def test_brief_intake_short_blueprint_defaults_and_explicit_kling_floor():
    omitted = compile_brief_to_shot_contract(
        {"route": "BlueprintRoute", "duration_s": 1.5, "prompt": "short bridge"}
    )
    assert omitted["blueprint"]["provider"] == "grok_imagine"
    assert omitted["duration_s"] == 1.5
    assert ValidationGate().validate_shot_contract(omitted).passed

    defaulted = compile_brief_to_shot_contract({"route": "BlueprintRoute", "prompt": "default"})
    assert defaulted["blueprint"]["provider"] == "kling"
    assert defaulted["duration_s"] == 3.0

    rejected = validate_brief_request(
        {"route": "BlueprintRoute", "duration_s": 1.5, "provider": "kling"}
    )
    assert rejected.accepted is False
    assert any("Kling minimum 3 s" in e for e in rejected.errors)


def test_prompt_compiler_omitted_provider_uses_shared_rule():
    grok_legacy = _blueprint_contract(control_mode="image_to_video", prompt="legacy grok")
    grok_legacy["blueprint"].pop("provider", None)
    compiled = compile_structured_prompt(grok_legacy, strict=False)
    assert compiled.provider == "grok_imagine"

    short = _blueprint_contract(control_mode="image_to_video", prompt="short", image="hero.png")
    short["blueprint"].pop("provider", None)
    short["duration_s"] = 1.5
    compiled_short = compile_structured_prompt(short, strict=False)
    assert compiled_short.provider == "grok_imagine"


def test_readme_and_pipeline_document_kling_code_default():
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    pipeline = (ROOT / "PIPELINE.md").read_text(encoding="utf-8")
    sentence = (
        "In code, the default SkinProvider is `kling`: a shot that omits its provider uses Kling, "
        "except a shot shorter than Kling's 3 s minimum or whose `control_mode` is Grok-only "
        "(`image_to_video` or `pinned_keyframes`), which stays on `grok_imagine`. Execution still "
        "defaults to `$0` `manual_handoff`, and live paid calls stay blocked unless paid spend is "
        "explicitly allowed."
    )
    node = (
        'SP["SkinProvider: Kling (primary and code default), Grok Imagine (secondary, testing), '
        'Seedance, Runway"]'
    )
    assert sentence in readme
    assert sentence in pipeline
    assert node in readme
    assert node in pipeline
    assert "Grok Imagine native 1080p single-image vs 720p multi-ref/keyframes guard" in readme
    assert (
        "For Grok Imagine, native 1080p path for single-image `image_to_video` vs required upscale "
        "for multi-ref / pinned-keyframe paths"
    ) in pipeline
    assert "Kling is the studio's primary video provider" in readme
    assert "secondary, used mostly for testing" in readme
    assert "Kling is the studio's primary video provider" in pipeline
    assert "secondary, used mostly for testing" in pipeline


def test_validation_gate_infers_grok_mode_from_shared_helper():
    from animepipe.skinning.provider import infer_grok_control_mode

    pinned = _blueprint_contract(image="hero.png", last_frame="end.png")
    pinned["blueprint"].pop("provider", None)
    pinned["blueprint"].pop("control_mode", None)
    pinned["duration_s"] = 1.5
    pinned["post"]["upscale"] = "ffmpeg_lanczos"
    assert infer_grok_control_mode(pinned) == "pinned_keyframes"
    assert resolve_provider(pinned) == "grok_imagine"
    pinned_result = ValidationGate().validate_shot_contract(pinned)
    assert pinned_result.passed, pinned_result.errors
    spec = GrokImagineProvider().compile_handoff_spec(pinned)
    assert spec["control_mode"] == "pinned_keyframes"

    top_level = _blueprint_contract(image="hero.png", last_frame="end.png")
    top_level["blueprint"].pop("provider", None)
    top_level["blueprint"].pop("control_mode", None)
    top_level["control_mode"] = "pinned_keyframes"
    top_level["duration_s"] = 1.5
    top_level["post"]["upscale"] = "ffmpeg_lanczos"
    assert infer_grok_control_mode(top_level) == "pinned_keyframes"
    from animepipe.contract.validation_gate import _with_resolved_omitted_provider

    filled = _with_resolved_omitted_provider(top_level)
    assert filled["blueprint"]["provider"] == "grok_imagine"
    assert filled["blueprint"]["control_mode"] == "pinned_keyframes"


def test_brief_intake_seedance_and_runway_get_supported_control_modes():
    from animepipe.skinning.registry import get_skin_provider

    for provider_name in ("seedance", "runway"):
        contract = compile_brief_to_shot_contract(
            {
                "route": "BlueprintRoute",
                "duration_s": 4.0,
                "provider": provider_name,
                "prompt": "synthetic brief",
            }
        )
        assert contract["blueprint"]["provider"] == provider_name
        mode = contract["blueprint"]["control_mode"]
        assert mode != "start_end_frame"
        skin = get_skin_provider(provider_name)
        assert mode in skin.supported_control_modes
        assert ValidationGate().validate_shot_contract(contract).passed
        compiled = skin.compile_handoff_manifest(contract)
        assert compiled["control_mode"] == mode


def test_huge_integer_duration_is_rejected_cleanly():
    with pytest.raises(ValueError, match="duration_s is invalid"):
        default_provider_for_omitted({}, duration_s=10**10000)


def test_prompt_compiler_omitted_blueprint_provider_uses_shared_resolver():
    from animepipe.skinning.prompt_compiler import compile_provider_prompt, resolve_provider as prompt_resolve

    omitted = _blueprint_contract(control_mode="start_end_frame", prompt="synthetic placeholder subject")
    omitted["blueprint"].pop("provider", None)
    omitted["duration_s"] = 4.0
    assert prompt_resolve(omitted) == "kling"
    compiled = compile_provider_prompt(omitted, validate=False)
    assert compiled.provider == "kling"

    grok_legacy = _blueprint_contract(control_mode="image_to_video", prompt="legacy grok")
    grok_legacy["blueprint"].pop("provider", None)
    assert prompt_resolve(grok_legacy) == "grok_imagine"


def test_prompt_ab_default_provider_uses_shared_kling_constant():
    from animepipe.provider_defaults import KLING_PROVIDER
    from animepipe.skinning.prompt_ab import build_roll_telemetry

    record = build_roll_telemetry(
        shot_id="syn_default",
        variant_id="baseline",
        model_target="kling-4.0",
        duration_s=3.0,
        outcome="pass",
        compiled_prompt="synthetic placeholder",
    )
    assert record.provider == KLING_PROVIDER


def test_paid_gates_stay_closed_for_default_kling():
    with pytest.raises(PermissionError):
        get_skin_provider("kling", execution_mode="api_live", allow_paid=False)
    with pytest.raises(PermissionError):
        get_skin_provider("kling", paid=True)
    provider = get_skin_provider("kling")
    assert isinstance(provider, KlingProvider)
