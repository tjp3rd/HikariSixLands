"""Unit tests for the SkinProvider registry (animepipe/skinning/registry.py)."""

from __future__ import annotations

import dataclasses
from pathlib import Path

import pytest

from animepipe.skinning import registry as reg
from animepipe.skinning.kling_provider import KlingProvider
from animepipe.skinning.provider import GrokImagineProvider, SkinProvider
from animepipe.skinning.registry import (
    ProviderCapabilities,
    get_provider_capabilities,
    get_skin_provider,
    list_skin_providers,
    register_skin_provider,
    unregister_skin_provider,
)

REGISTRY_SOURCE = Path(reg.__file__)


@pytest.fixture(autouse=True)
def _restore_registry():
    snapshot = dict(reg._REGISTRY)
    yield
    reg._REGISTRY.clear()
    reg._REGISTRY.update(snapshot)


class _CustomProvider:
    name = "custom_demo"
    supported_control_modes: tuple[str, ...] = ("image_to_video",)

    def __init__(self, tag: str = "default") -> None:
        self.tag = tag

    def execute(self, contract: dict, output_dir: Path) -> dict:
        return {}


def _caps(name: str = "demo", **overrides) -> ProviderCapabilities:
    base = dict(
        name=name,
        supported_control_modes=("image_to_video",),
        max_duration_sec=10.0,
        supports_api_live=True,
        default_free_tier=True,
    )
    base.update(overrides)
    return ProviderCapabilities(**base)


# --------------------------------------------------------------------------- #
# Factory lookup
# --------------------------------------------------------------------------- #
def test_list_includes_builtin_providers_sorted():
    names = list_skin_providers()
    assert "grok_imagine" in names and "kling" in names
    assert names == sorted(names)
    assert len(names) == len(set(names))


def test_get_grok_imagine_provider():
    provider = get_skin_provider("grok_imagine")
    assert isinstance(provider, GrokImagineProvider)
    assert provider.name == "grok_imagine"
    assert isinstance(provider, SkinProvider)


def test_get_kling_provider_and_forwards_kwargs(tmp_path):
    provider = get_skin_provider("kling", path_base=tmp_path)
    assert isinstance(provider, KlingProvider)
    assert provider.name == "kling"
    assert provider.path_base == tmp_path


def test_factory_returns_fresh_instances():
    assert get_skin_provider("kling") is not get_skin_provider("kling")


def test_explicit_manual_handoff_is_allowed():
    assert isinstance(get_skin_provider("grok_imagine", execution_mode="manual_handoff"), GrokImagineProvider)


# --------------------------------------------------------------------------- #
# Unknown provider / invalid arguments
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("name", ["unknown_provider", "", "Grok_Imagine", None, 3])
def test_unknown_provider_rejected(name):
    with pytest.raises(ValueError, match="unknown SkinProvider"):
        get_skin_provider(name)


def test_unknown_provider_error_lists_registered_names():
    with pytest.raises(ValueError, match="grok_imagine, kling"):
        get_provider_capabilities("nope")


def test_unknown_execution_mode_rejected():
    with pytest.raises(ValueError, match="unknown execution_mode"):
        get_skin_provider("kling", execution_mode="live")


@pytest.mark.parametrize("value", ["false", 1, None])
def test_non_bool_allow_paid_rejected(value):
    with pytest.raises(ValueError, match="allow_paid must be a bool"):
        get_skin_provider("kling", allow_paid=value)


def test_non_bool_paid_rejected():
    with pytest.raises(ValueError, match="paid must be a bool"):
        get_skin_provider("kling", paid="yes")


# --------------------------------------------------------------------------- #
# Capability introspection
# --------------------------------------------------------------------------- #
def test_capabilities_are_frozen():
    caps = get_provider_capabilities("grok_imagine")
    assert isinstance(caps, ProviderCapabilities)
    with pytest.raises(dataclasses.FrozenInstanceError):
        setattr(caps, "name", "other")


def test_grok_imagine_capabilities():
    caps = get_provider_capabilities("grok_imagine")
    assert caps.name == "grok_imagine"
    assert caps.supported_control_modes == GrokImagineProvider.supported_control_modes
    assert caps.max_duration_sec == 15.0
    assert caps.supports_api_live is True
    assert caps.default_free_tier is True


def test_kling_capabilities():
    caps = get_provider_capabilities("kling")
    assert caps.name == "kling"
    assert caps.supported_control_modes == KlingProvider.supported_control_modes
    assert caps.max_duration_sec == reg.SHOT_CONTRACT_MAX_DURATION_S
    assert caps.default_free_tier is True


def test_capabilities_fields_match_spec():
    fields = [f.name for f in dataclasses.fields(ProviderCapabilities)]
    assert fields == [
        "name", "supported_control_modes", "max_duration_sec",
        "supports_api_live", "default_free_tier", "notes",
    ]
    assert ProviderCapabilities("x", ("a",), 1, True, True).notes == ""


def test_capabilities_normalize_modes_to_tuple():
    caps = ProviderCapabilities("x", ["a", "b"], 2, False, True)
    assert caps.supported_control_modes == ("a", "b")


@pytest.mark.parametrize(
    "overrides",
    [
        {"name": "Bad Name"},
        {"supported_control_modes": ()},
        {"supported_control_modes": ("",)},
        {"max_duration_sec": 0},
        {"max_duration_sec": -1},
        {"supports_api_live": "yes"},
        {"default_free_tier": 1},
        {"notes": None},
    ],
)
def test_capabilities_validation(overrides):
    with pytest.raises(ValueError):
        _caps(**overrides)


# --------------------------------------------------------------------------- #
# Custom registration
# --------------------------------------------------------------------------- #
def test_register_custom_provider_and_build_it():
    register_skin_provider("custom_demo", _CustomProvider, _caps("custom_demo"))
    assert "custom_demo" in list_skin_providers()
    provider = get_skin_provider("custom_demo", tag="x")
    assert isinstance(provider, _CustomProvider)
    assert provider.tag == "x"
    assert get_provider_capabilities("custom_demo") == _caps("custom_demo")


def test_register_duplicate_rejected_unless_replace():
    register_skin_provider("custom_demo", _CustomProvider, _caps("custom_demo"))
    with pytest.raises(ValueError, match="already registered"):
        register_skin_provider("custom_demo", _CustomProvider, _caps("custom_demo"))
    with pytest.raises(ValueError, match="already registered"):
        register_skin_provider("kling", _CustomProvider, _caps("kling"))
    register_skin_provider("custom_demo", _CustomProvider, _caps("custom_demo", max_duration_sec=4.0), replace=True)
    assert get_provider_capabilities("custom_demo").max_duration_sec == 4.0


@pytest.mark.parametrize("name", ["Bad", "1abc", "", "has-dash", None])
def test_register_invalid_name_rejected(name):
    with pytest.raises(ValueError, match="invalid SkinProvider name"):
        register_skin_provider(name, _CustomProvider, _caps("custom_demo"))


def test_register_rejects_bad_factory_caps_and_name_mismatch():
    with pytest.raises(ValueError, match="callable"):
        register_skin_provider("custom_demo", "not callable", _caps("custom_demo"))
    with pytest.raises(ValueError, match="ProviderCapabilities"):
        register_skin_provider("custom_demo", _CustomProvider, {"name": "custom_demo"})
    with pytest.raises(ValueError, match="does not match"):
        register_skin_provider("custom_demo", _CustomProvider, _caps("other_name"))


def test_unregister_custom_but_not_builtin():
    register_skin_provider("custom_demo", _CustomProvider, _caps("custom_demo"))
    unregister_skin_provider("custom_demo")
    assert "custom_demo" not in list_skin_providers()
    with pytest.raises(ValueError, match="cannot be unregistered"):
        unregister_skin_provider("kling")


def test_api_live_unsupported_provider_rejected():
    register_skin_provider("custom_demo", _CustomProvider, _caps("custom_demo", supports_api_live=False))
    with pytest.raises(ValueError, match="does not support api_live"):
        get_skin_provider("custom_demo", execution_mode="api_live", allow_paid=True)


# --------------------------------------------------------------------------- #
# Hard $0 guard
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("name", ["grok_imagine", "kling"])
def test_api_live_blocked_by_default(name):
    with pytest.raises(PermissionError, match=r"allow_paid is false"):
        get_skin_provider(name, execution_mode="api_live")
    with pytest.raises(PermissionError, match=r"\$0 default"):
        get_skin_provider(name, execution_mode="api_live", allow_paid=False)


@pytest.mark.parametrize("name", ["grok_imagine", "kling"])
def test_paid_flag_blocked_by_default(name):
    with pytest.raises(PermissionError, match="paid Skinning"):
        get_skin_provider(name, paid=True)


def test_api_live_allowed_with_explicit_allow_paid():
    assert isinstance(get_skin_provider("kling", execution_mode="api_live", allow_paid=True), KlingProvider)
    assert isinstance(get_skin_provider("grok_imagine", paid=True, allow_paid=True), GrokImagineProvider)


def test_paid_only_provider_blocked_without_allow_paid():
    register_skin_provider("custom_demo", _CustomProvider, _caps("custom_demo", default_free_tier=False))
    with pytest.raises(PermissionError, match="no free tier"):
        get_skin_provider("custom_demo")
    assert isinstance(get_skin_provider("custom_demo", allow_paid=True), _CustomProvider)


def test_custom_provider_api_live_guard():
    register_skin_provider("custom_demo", _CustomProvider, _caps("custom_demo"))
    with pytest.raises(PermissionError):
        get_skin_provider("custom_demo", execution_mode="api_live")


# --------------------------------------------------------------------------- #
# Portability / banned terms
# --------------------------------------------------------------------------- #
def test_registry_source_has_no_absolute_or_banned_strings():
    text = REGISTRY_SOURCE.read_text(encoding="utf-8")
    for banned in ("/" + "workspace", "anim" + "pipe", "Shot" + "Manifest", "Sheet" + "Manifest"):
        assert banned not in text
    assert "I" + "GS" not in text.split()
    for caps_name in list_skin_providers():
        assert "/" + "workspace" not in get_provider_capabilities(caps_name).notes
