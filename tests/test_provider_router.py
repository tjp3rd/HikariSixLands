"""Unit tests for the $0-safe SkinProvider capability router (animepipe v1.5)."""

from __future__ import annotations

import dataclasses
import json
from pathlib import Path

import pytest

from animepipe.skinning import provider_router as pr
from animepipe.skinning.provider_router import (
    RoutingDecision,
    RoutingRequest,
    list_routable_providers,
    select_skin_provider,
)
from tests.private_term_hashes import private_term_hit_count

MODULE_SOURCE = Path(pr.__file__)
TEST_SOURCE = Path(__file__)


def _req(route_kind: str = "blueprint", **kw) -> RoutingRequest:
    base = {"needs_control_pass": False, "duration_s": 4.0, "width": 1920, "height": 1080}
    base.update(kw)
    return RoutingRequest(route_kind=route_kind, **base)


# --- default routing -------------------------------------------------------


def test_short_blueprint_without_provider_is_not_routed_to_kling():
    decision = select_skin_provider(_req(duration_s=1.5))
    assert decision.provider_id != "kling"
    assert decision.provider_id == "grok_imagine"


@pytest.mark.parametrize(
    "control_mode",
    ["ref_image", "start_end_frame", "video_to_video", "motion_control"],
)
def test_short_kling_only_control_mode_raises(control_mode):
    with pytest.raises(ValueError, match=r"requires Kling, and Kling's minimum is 3 s"):
        select_skin_provider(_req(duration_s=1.0, control_mode=control_mode))


@pytest.mark.parametrize("control_mode", ["image_to_video", "pinned_keyframes"])
def test_short_grok_control_mode_routes_to_grok_imagine(control_mode):
    decision = select_skin_provider(_req(duration_s=1.0, control_mode=control_mode))
    assert decision.provider_id == "grok_imagine"
    assert decision.mode == "manual_handoff"


@pytest.mark.parametrize(
    "control_mode",
    ["ref_image", "start_end_frame", "video_to_video", "motion_control"],
)
def test_preferred_grok_with_short_kling_only_mode_is_rejected(control_mode):
    with pytest.raises(
        ValueError,
        match=r"no provider supports control_mode .* Kling's minimum is 3 s; Grok Imagine does not support the mode",
    ):
        select_skin_provider(
            _req(duration_s=1.0, control_mode=control_mode, preferred_provider="grok_imagine")
        )


def test_preferred_grok_does_not_fall_back_to_kling_under_three_seconds():
    decision = select_skin_provider(
        _req(duration_s=1.5, preferred_provider="grok_imagine")
    )
    assert decision.provider_id == "grok_imagine"
    fallback = select_skin_provider(
        _req(duration_s=1.5, preferred_provider="grok_imagine"),
        available_providers=["kling", "local_stub"],
    )
    assert fallback.provider_id != "kling"
    assert fallback.provider_id == "local_stub"
    assert any("minimum duration is 3 s" in reason for reason in fallback.reasons)


def test_default_blueprint_routes_to_kling_manual_handoff():
    decision = select_skin_provider(_req("blueprint"))
    assert decision.provider_id == "kling"
    assert decision.mode == "manual_handoff"
    assert decision.estimated_cost_usd == 0.0


def test_default_hero_frame_routes_to_grok_imagine_manual_handoff():
    decision = select_skin_provider(_req("hero_frame"))
    assert decision.provider_id == "grok_imagine"
    assert decision.mode == "manual_handoff"
    assert decision.estimated_cost_usd == 0.0


def test_default_puppet_routes_to_local_deterministic_renderer():
    decision = select_skin_provider(_req("puppet"))
    assert decision.provider_id == "puppet_2d"
    assert decision.mode == "local_deterministic"
    assert decision.fallback_chain[-1] == "local_stub"


def test_request_defaults():
    request = _req()
    assert request.allow_paid is False
    assert request.preferred_provider is None
    assert request.require_local is True


def test_require_local_still_allows_local_manual_handoff():
    assert select_skin_provider(_req(require_local=True)).mode == "manual_handoff"
    assert select_skin_provider(_req(require_local=False)).mode == "manual_handoff"


def test_decision_is_deterministic_and_json_ready():
    a = select_skin_provider(_req())
    b = select_skin_provider(_req())
    assert a == b
    payload = a.to_dict()
    assert json.loads(json.dumps(payload)) == payload
    assert payload["fallback_chain"] == list(a.fallback_chain)
    assert set(payload) == {"provider_id", "mode", "estimated_cost_usd", "reasons", "fallback_chain"}


def test_dataclasses_are_frozen():
    with pytest.raises(dataclasses.FrozenInstanceError):
        _req().width = 10
    with pytest.raises(dataclasses.FrozenInstanceError):
        select_skin_provider(_req()).mode = "local_stub"


# --- capability matching ---------------------------------------------------


def test_puppet_needing_control_pass_falls_to_manual_handoff_provider():
    decision = select_skin_provider(_req("puppet", needs_control_pass=True))
    assert decision.provider_id == "grok_imagine"
    assert decision.mode == "manual_handoff"
    assert "puppet_2d" not in decision.fallback_chain
    assert any("puppet_2d does not provide a control pass" in r for r in decision.reasons)


def test_long_duration_excludes_seedance_free_tier_cap():
    decision = select_skin_provider(_req(duration_s=12.0))
    assert "seedance" not in decision.fallback_chain
    assert any("seedance max duration" in r for r in decision.reasons)


def test_short_duration_keeps_seedance():
    assert "seedance" in select_skin_provider(_req(duration_s=10.0)).fallback_chain


def test_control_pass_never_routes_to_local_stub():
    decision = select_skin_provider(_req(needs_control_pass=True))
    assert "local_stub" not in decision.fallback_chain


def test_available_subset_limits_candidates():
    decision = select_skin_provider(_req(), available_providers=["kling", "local_stub"])
    assert decision.provider_id == "kling"
    assert decision.fallback_chain == ("local_stub",)


def test_stub_only_blueprint_uses_local_stub():
    decision = select_skin_provider(_req(), available_providers=["local_stub"])
    assert decision.provider_id == "local_stub"
    assert decision.mode == "local_stub"
    assert decision.fallback_chain == ()


def test_no_eligible_provider_raises():
    with pytest.raises(ValueError, match=r"no .0-safe provider"):
        select_skin_provider(_req(needs_control_pass=True), available_providers=["local_stub"])
    with pytest.raises(ValueError, match="no candidate providers"):
        select_skin_provider(_req(), available_providers=[])


def test_available_providers_order_does_not_change_result():
    a = select_skin_provider(_req(), available_providers=["runway", "kling", "grok_imagine"])
    b = select_skin_provider(_req(), available_providers=["grok_imagine", "runway", "kling"])
    assert a == b


@pytest.mark.parametrize("bad", ["kling", b"kling", 5, ["nope_provider"], ["Bad"], [None]])
def test_invalid_available_providers_rejected(bad):
    with pytest.raises(ValueError):
        select_skin_provider(_req(), available_providers=bad)


def test_non_request_rejected():
    with pytest.raises(ValueError, match="RoutingRequest"):
        select_skin_provider({"route_kind": "blueprint"})


def test_list_routable_providers():
    names = list_routable_providers()
    assert names == sorted(names)
    for expected in ("grok_imagine", "kling", "seedance", "runway", "puppet_2d", "local_stub"):
        assert expected in names


# --- preferred provider ----------------------------------------------------


def test_preferred_eligible_provider_is_selected():
    decision = select_skin_provider(_req(preferred_provider="kling"))
    assert decision.provider_id == "kling"
    assert decision.mode == "manual_handoff"
    assert "kling" not in decision.fallback_chain
    assert decision.fallback_chain[0] == "grok_imagine"


def test_preferred_ineligible_provider_falls_back_with_reason():
    decision = select_skin_provider(_req(duration_s=12.0, preferred_provider="seedance"))
    assert decision.provider_id == "kling"
    assert any("preferred_provider 'seedance' is not eligible" in r for r in decision.reasons)


def test_preferred_unavailable_provider_falls_back_with_reason():
    decision = select_skin_provider(
        _req(preferred_provider="kling"), available_providers=["grok_imagine", "runway"]
    )
    assert decision.provider_id == "grok_imagine"
    assert any("preferred_provider 'kling' is not available" in r for r in decision.reasons)


def test_preferred_local_stub_for_blueprint():
    decision = select_skin_provider(_req(preferred_provider="local_stub"))
    assert decision.provider_id == "local_stub"
    assert decision.mode == "local_stub"


def test_unknown_preferred_provider_rejected():
    with pytest.raises(ValueError, match="unknown preferred_provider"):
        select_skin_provider(_req(preferred_provider="not_a_provider"))


@pytest.mark.parametrize("bad", ["", "Kling", 3, "a b"])
def test_malformed_preferred_provider_rejected(bad):
    with pytest.raises(ValueError):
        _req(preferred_provider=bad)


# --- fallback chain --------------------------------------------------------


@pytest.mark.parametrize("route_kind", pr.ROUTE_KINDS)
def test_fallback_chain_is_deterministic_unique_and_excludes_choice(route_kind):
    decision = select_skin_provider(_req(route_kind))
    chain = decision.fallback_chain
    assert len(set(chain)) == len(chain)
    assert decision.provider_id not in chain
    assert chain == select_skin_provider(_req(route_kind)).fallback_chain


def test_fallback_chain_follows_fixed_preference_order():
    assert select_skin_provider(_req("blueprint")).fallback_chain == (
        "grok_imagine", "seedance", "runway", "local_stub",
    )
    assert select_skin_provider(_req("hero_frame")).fallback_chain == (
        "kling", "runway", "seedance", "local_stub",
    )


# --- $0 ceiling ------------------------------------------------------------


def test_paid_request_is_blocked():
    with pytest.raises(PermissionError, match="free-only"):
        select_skin_provider(_req(allow_paid=True))


@pytest.mark.parametrize("route_kind", pr.ROUTE_KINDS)
def test_every_route_costs_zero(route_kind):
    for control in (False, True):
        decision = select_skin_provider(_req(route_kind, needs_control_pass=control))
        assert decision.estimated_cost_usd == 0.0
        assert decision.mode in pr.ROUTING_MODES
        assert decision.mode != "api_live"


def test_decision_rejects_nonzero_cost_and_bad_mode():
    with pytest.raises(ValueError, match="0.0"):
        RoutingDecision("kling", "manual_handoff", 0.5, (), ())
    with pytest.raises(ValueError, match="mode"):
        RoutingDecision("kling", "api_live", 0.0, (), ())
    with pytest.raises(ValueError, match="fallback_chain"):
        RoutingDecision("kling", "manual_handoff", 0.0, (), ("kling",))


# --- invalid inputs --------------------------------------------------------


@pytest.mark.parametrize("bad", [0, -1, 15.5, float("nan"), float("inf"), "4", True, None])
def test_invalid_duration_rejected(bad):
    with pytest.raises(ValueError, match="duration_s"):
        _req(duration_s=bad)


@pytest.mark.parametrize("field", ["width", "height"])
@pytest.mark.parametrize("bad", [0, -10, 8193, 1.5, "100", True, None])
def test_invalid_dimensions_rejected(field, bad):
    with pytest.raises(ValueError, match=field):
        _req(**{field: bad})


@pytest.mark.parametrize("bad", ["", "BlueprintRoute", "video", None, 1])
def test_invalid_route_kind_rejected(bad):
    with pytest.raises(ValueError, match="route_kind"):
        _req(route_kind=bad)


@pytest.mark.parametrize("field", ["needs_control_pass", "allow_paid", "require_local"])
@pytest.mark.parametrize("bad", [1, 0, "false", None])
def test_non_bool_flags_rejected(field, bad):
    with pytest.raises(ValueError, match=field):
        _req(**{field: bad})


def test_integer_duration_is_normalized_to_float():
    assert _req(duration_s=4).duration_s == 4.0


# --- hygiene ---------------------------------------------------------------


def test_sources_have_no_private_retired_or_host_terms():
    for path in (MODULE_SOURCE, TEST_SOURCE):
        text = path.read_text(encoding="utf-8")
        low = text.lower()
        assert private_term_hit_count(text) == 0
        for retired in ("ani" "mpipe", "shot" "manifest", "sheet" "manifest"):
            assert retired not in low
        for host in ("/" "workspace/", "/" "home/box/"):
            assert host not in text
        for marker in ("# " "noqa", "# type" ": ignore", "# " "pragma"):
            assert marker not in text


def test_module_has_no_network_imports_and_explicit_all():
    text = MODULE_SOURCE.read_text(encoding="utf-8")
    for banned in ("urllib", "http", "socket", "requests"):
        assert f"import {banned}" not in text
    assert set(pr.__all__) <= set(dir(pr))
