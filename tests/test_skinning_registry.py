"""Unit tests for the SkinProvider registry (animepipe/skinning/registry.py)."""

from __future__ import annotations

import dataclasses
import json
from pathlib import Path

import pytest

from animepipe.skinning import registry as reg
from animepipe.skinning.kling_provider import KlingProvider
from animepipe.skinning.provider import GrokImagineProvider, SkinProvider
from animepipe.skinning.runway_provider import RunwayProvider
from animepipe.skinning.seedance_provider import SeedanceProvider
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
    assert caps.max_duration_sec == 45.0  # Kling 4.5 Preview ceiling (4.0: 3-30s, 4.5: 3-45s)
    assert caps.default_free_tier is True


def test_capabilities_fields_match_spec():
    fields = [f.name for f in dataclasses.fields(ProviderCapabilities)]
    assert fields == [
        "name", "supported_control_modes", "max_duration_sec",
        "supports_api_live", "default_free_tier", "notes",
        "supported_models", "max_reference_images", "max_keyframes",
        "supported_continuity_modes",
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

# --------------------------------------------------------------------------- #
# API Standards Audit Hardening (strict bool, finite bounds, secret hygiene)
# --------------------------------------------------------------------------- #
def test_provider_capabilities_rejects_non_finite_and_bool_duration():
    for bad in (float("inf"), float("-inf"), float("nan"), True, False, 0.0, -1.0):
        with pytest.raises(ValueError):
            _caps("custom_demo", max_duration_sec=bad)


@pytest.mark.parametrize("bad_allow", ["true", "false", 1, "yes", [True]])
def test_api_live_budget_rejects_non_bool_allow_paid(bad_allow, tmp_path):
    from animepipe.skinning.provider import validate_api_live_budget

    contract = {
        "shot_id": "s1",
        "budget": {
            "allow_paid": bad_allow,
            "max_cost_usd": 1.0,
            "estimated_cost_usd": 0.1,
        },
        "blueprint": {"execution_mode": "api_live", "control_mode": "image_to_video"},
    }
    with pytest.raises(PermissionError, match="allow_paid"):
        validate_api_live_budget(contract)
    with pytest.raises(PermissionError, match="allow_paid"):
        GrokImagineProvider().execute(contract, tmp_path / "grok")
    with pytest.raises(PermissionError, match="allow_paid"):
        KlingProvider().execute(
            {**contract, "blueprint": {"execution_mode": "api_live", "control_mode": "ref_image"}},
            tmp_path / "kling",
        )


@pytest.mark.parametrize(
    "bad_est",
    [float("nan"), float("inf"), float("-inf"), -0.01, True, False, "0.1"],
)
def test_api_live_budget_rejects_non_finite_negative_or_bool_cost(bad_est):
    from animepipe.skinning.provider import validate_api_live_budget

    contract = {
        "shot_id": "s1",
        "budget": {
            "allow_paid": True,
            "max_cost_usd": 5.0,
            "estimated_cost_usd": bad_est,
        },
    }
    with pytest.raises(PermissionError, match="estimated_cost_usd"):
        validate_api_live_budget(contract)


def test_grok_api_live_rejects_whitespace_only_api_key(monkeypatch, tmp_path):
    monkeypatch.setenv("XAI_API_KEY", "   \t\n  ")
    contract = {
        "shot_id": "s1",
        "budget": {"allow_paid": True, "max_cost_usd": 1.0, "estimated_cost_usd": 0.1},
        "blueprint": {"execution_mode": "api_live", "control_mode": "image_to_video"},
    }
    receipt = GrokImagineProvider().execute(contract, tmp_path / "grok")
    assert receipt["status"] == "missing_api_key"
    assert receipt["passed"] is False


def test_json_rpc_rejects_non_finite_request_id_and_circular_payload():
    from animepipe.adapter.json_rpc import INVALID_REQUEST, _jsonable, handle_rpc_request

    for bad_id in (float("nan"), float("inf"), float("-inf")):
        resp = handle_rpc_request({"jsonrpc": "2.0", "method": "list_recipes", "id": bad_id})
        assert resp["error"]["code"] == INVALID_REQUEST
        assert resp["id"] is None

    cyclic: dict = {}
    cyclic["self"] = cyclic
    with pytest.raises(ValueError, match="circular"):
        _jsonable(cyclic)


# --------------------------------------------------------------------------- #
# Slice 1 polish: numeric edge cases in the manual-handoff providers
# --------------------------------------------------------------------------- #
_MANUAL_HANDOFF_PROVIDERS = {
    "kling": (KlingProvider, {"control_mode": "ref_image", "image": "a.png", "prompt": "p"}),
    "seedance": (SeedanceProvider, {"control_mode": "image_to_video", "image": "a.png", "prompt": "p"}),
    "runway": (RunwayProvider, {"control_mode": "image_to_video", "image": "a.png", "prompt": "p"}),
}


def _manual_handoff(name: str, tmp_path: Path, **fields):
    cls, base = _MANUAL_HANDOFF_PROVIDERS[name]
    return cls().execute({"shot_id": "s1", "blueprint": {**base, **fields}}, tmp_path / name)


PROVIDERS = sorted(_MANUAL_HANDOFF_PROVIDERS)


def test_manual_handoff_baseline_contract_is_valid(tmp_path):
    for name in PROVIDERS:
        r = _manual_handoff(name, tmp_path, duration_s=4.0)
        assert r["status"] == "awaiting_manual_handoff", (name, r)


@pytest.mark.parametrize("name", PROVIDERS)
@pytest.mark.parametrize("field", ["duration_s", "gap_bridge_s"])
@pytest.mark.parametrize("bad", [True, False])
def test_manual_handoff_rejects_bool_duration_and_gap(name, field, bad, tmp_path):
    r = _manual_handoff(name, tmp_path, **{field: bad})
    assert r["status"] == "invalid_blueprint", (name, field, bad, r)
    assert r["passed"] is False
    assert any(field in e and "finite number" in e for e in r["errors"]), r["errors"]
    assert not list((tmp_path / name).glob("*.json"))


@pytest.mark.parametrize("name", PROVIDERS)
@pytest.mark.parametrize("field", ["duration_s", "gap_bridge_s"])
def test_manual_handoff_huge_int_returns_invalid_blueprint(name, field, tmp_path):
    r = _manual_handoff(name, tmp_path, **{field: 10**400})
    assert r["status"] == "invalid_blueprint", (name, field, r)
    assert r["passed"] is False
    assert r["errors"]


@pytest.mark.parametrize("name", PROVIDERS)
@pytest.mark.parametrize(
    "bad", [float("nan"), float("inf"), float("-inf"), "nan", "inf"],
)
def test_manual_handoff_rejects_non_finite_duration(name, bad, tmp_path):
    r = _manual_handoff(name, tmp_path, duration_s=bad)
    assert r["status"] == "invalid_blueprint", (name, bad, r)
    assert r["passed"] is False


@pytest.mark.parametrize("name", PROVIDERS)
def test_manual_handoff_numeric_strings_and_ints_still_accepted(name, tmp_path):
    for good in (4, 4.0, "4.0"):
        r = _manual_handoff(name, tmp_path / repr(good), duration_s=good)
        assert r["status"] == "awaiting_manual_handoff", (name, good, r)
    r = _manual_handoff(name, tmp_path / "gap", gap_bridge_s=2.0)
    assert r["status"] == "awaiting_manual_handoff", (name, r)


def test_grok_missing_manual_clip_error_uses_basename_only(tmp_path):
    missing = tmp_path / "deep" / "nope.mp4"
    r = GrokImagineProvider().execute(
        {"shot_id": "s1", "blueprint": {"manual_clip_path": str(missing)}}, tmp_path / "grok"
    )
    assert r["status"] == "awaiting_manual_handoff"
    assert r["errors"] == ["manual_clip_path not found: nope.mp4"]
    assert str(tmp_path) not in " ".join(r["errors"])


@pytest.mark.parametrize("field", ["duration_s", "gap_bridge_s"])
def test_grok_provider_rejects_huge_int_without_overflow_crash(tmp_path: Path, field: str) -> None:
    provider = get_skin_provider("grok_imagine")
    contract = {
        "shot_id": "shot_grok_overflow",
        "blueprint": {
            "first_frame_path": str(tmp_path / "hero.png"),
            field: 10**400,
        },
    }
    receipt = provider.execute(contract, tmp_path / "out")
    assert receipt["status"] == "invalid_blueprint"
    assert receipt["passed"] is False


# --------------------------------------------------------------------------- #
# Slice 1 Pass 1 (review) fixes: numeric edge cases, portable paths, symlinks
# --------------------------------------------------------------------------- #
NAN = float("nan")
INF = float("inf")

_ALL_PROVIDERS = {
    "grok_imagine": (GrokImagineProvider, {"image": "a.png", "prompt": "p"}),
    "kling": (KlingProvider, {"control_mode": "ref_image", "image": "a.png", "prompt": "p"}),
    "seedance": (SeedanceProvider, {"control_mode": "image_to_video", "image": "a.png", "prompt": "p"}),
    "runway": (RunwayProvider, {"control_mode": "image_to_video", "image": "a.png", "prompt": "p"}),
}
ALL_PROVIDERS = sorted(_ALL_PROVIDERS)


def _files(path: Path) -> list[str]:
    return sorted(x.name for x in path.rglob("*")) if path.exists() else []


# --- Must-Fix 1: budget OverflowError on api_live ------------------------------
@pytest.mark.parametrize("name", ["grok_imagine", "kling", "seedance"])
@pytest.mark.parametrize(
    "budget",
    [
        {"allow_paid": True, "estimated_cost_usd": 10**400, "max_cost_usd": 1.0},
        {"allow_paid": True, "estimated_cost_usd": -(10**400), "max_cost_usd": 1.0},
        {"allow_paid": True, "estimated_cost_usd": 0.5, "max_cost_usd": 10**400},
        {"allow_paid": True, "estimated_cost_usd": 0.5, "max_cost_usd": -(10**400)},
    ],
)
def test_api_live_huge_int_budget_raises_permission_error(name, budget, tmp_path):
    cls, base = _ALL_PROVIDERS[name]
    contract = {
        "shot_id": "s1",
        "blueprint": {**base, "execution_mode": "api_live"},
        "budget": budget,
    }
    with pytest.raises(PermissionError, match="finite non-negative number"):
        cls().execute(contract, tmp_path / "out")
    assert _files(tmp_path / "out") == []


def test_parse_finite_nonneg_float_overflow_is_permission_error():
    from animepipe.skinning.provider import _parse_finite_nonneg_float

    for bad in (10**400, -(10**400)):
        with pytest.raises(PermissionError):
            _parse_finite_nonneg_float(bad, "estimated_cost_usd", "Skinning")
    assert _parse_finite_nonneg_float(2, "estimated_cost_usd", "Skinning") == 2.0


# --- Must-Fix 2: NaN/Inf seed ---------------------------------------------------
@pytest.mark.parametrize("name", ALL_PROVIDERS)
@pytest.mark.parametrize("seed", [NAN, INF, -INF, {"nested": [NAN]}, [INF]])
def test_non_finite_seed_is_invalid_blueprint_with_no_leftover_files(name, seed, tmp_path):
    cls, base = _ALL_PROVIDERS[name]
    out = tmp_path / "out"
    r = cls().execute({"shot_id": "s1", "blueprint": dict(base), "seed": seed}, out)
    assert r["status"] == "invalid_blueprint", r
    assert r["passed"] is False
    assert _files(out) == []


@pytest.mark.parametrize("name", ALL_PROVIDERS)
@pytest.mark.parametrize("seed", [None, 7, -1, 7.5, True, "7"])
def test_previously_accepted_seed_values_still_compile(name, seed, tmp_path):
    cls, base = _ALL_PROVIDERS[name]
    r = cls().execute({"shot_id": "s1", "blueprint": dict(base), "seed": seed}, tmp_path / "out")
    assert r["status"] == "awaiting_manual_handoff", r


def test_write_bundle_serialises_before_writing_prompt(tmp_path):
    for cls in (SeedanceProvider, RunwayProvider):
        out = tmp_path / cls.__name__
        with pytest.raises(ValueError):
            cls.write_bundle({"prompt": "p", "seed": NAN}, out)
        assert _files(out) == []


# --- Must-Fix 3: keyframe timestamp_s ------------------------------------------
@pytest.mark.parametrize(
    ("name", "mode"), [("grok_imagine", "pinned_keyframes"), ("kling", "ref_image")]
)
@pytest.mark.parametrize("ts", [NAN, INF, -INF, True, False, 10**400, -(10**400), None, [1]])
def test_bad_keyframe_timestamp_is_invalid_blueprint(name, mode, ts, tmp_path):
    cls, base = _ALL_PROVIDERS[name]
    bp = {**base, "control_mode": mode, "keyframes": [{"image": "k.png", "timestamp_s": ts}]}
    out = tmp_path / "out"
    r = cls().execute({"shot_id": "s1", "blueprint": bp}, out)
    assert r["status"] == "invalid_blueprint", r
    assert _files(out) == []


@pytest.mark.parametrize(
    ("name", "mode"), [("grok_imagine", "pinned_keyframes"), ("kling", "ref_image")]
)
def test_finite_keyframe_timestamps_still_accepted(name, mode):
    cls, base = _ALL_PROVIDERS[name]
    for ts in (1, 1.5, "1.0", 0):
        bp = {**base, "control_mode": mode, "keyframes": [{"image": "k.png", "timestamp_s": ts}]}
        spec = cls().compile_handoff_spec({"shot_id": "s1", "blueprint": bp})
        assert spec["keyframes"][0]["timestamp_s"] == float(ts)


# --- Should-Fix 4: missing relative manual_clip_path ----------------------------
_CLIP_PROVIDERS = ["kling", "seedance", "runway"]


@pytest.mark.parametrize("name", _CLIP_PROVIDERS)
@pytest.mark.parametrize(
    ("clip", "label"),
    [
        ("../outside/missing.mp4", "missing.mp4"),
        ("..", "<invalid>"),
        ("/", "<invalid>"),
        ("sub/dir/missing.mp4", "missing.mp4"),
        ("/workspace/secret/deep/missing.mp4", "missing.mp4"),
    ],
)
def test_missing_manual_clip_reports_basename_without_raising(name, clip, label, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    cls, base = _ALL_PROVIDERS[name]
    r = cls().execute(
        {"shot_id": "s1", "blueprint": {**base, "manual_clip_path": clip}}, tmp_path / "out"
    )
    assert r["status"] == "awaiting_manual_handoff", r
    assert r["errors"] == [f"manual_clip_path not found: {label}"]


@pytest.mark.parametrize("name", _CLIP_PROVIDERS)
@pytest.mark.parametrize(("clip", "label"), [("..", "<invalid>"), ("/", "<invalid>"),
                                             ("../outside/missing.mp4", "missing.mp4")])
def test_ingest_clip_missing_reports_basename_without_raising(name, clip, label, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    cls, _ = _ALL_PROVIDERS[name]
    r = cls().ingest_clip(clip, tmp_path / "out", "s1")
    assert r["status"] == "manual_clip_missing"
    assert r["errors"] == [f"manual clip not found: {label}"]


# --- Should-Fix 5 & 6: OverflowError in fallback ladder and registry ------------
def test_fallback_ladder_huge_duration_does_not_overflow():
    from animepipe.skinning.fallback_ladder import select_fallback_rung

    base = {"shot_id": "s", "route": "BlueprintRoute", "duration_s": 10**400,
            "blueprint": {"provider": "grok_imagine"}}
    updated, audit = select_fallback_rung(base, "failed")
    assert audit["rung"] == 2
    assert updated["blueprint"]["gap_bridge_s"] == 2.0
    rung2 = {**updated, "duration_s": -(10**400)}
    updated3, audit3 = select_fallback_rung(rung2, "failed")
    assert audit3["rung"] == 3
    assert updated3["route"] == "PuppetRoute"


@pytest.mark.parametrize("bad", [10**400, -(10**400)])
def test_provider_capabilities_huge_duration_raises_value_error(bad):
    with pytest.raises(ValueError, match="max_duration_sec"):
        _caps("demo", max_duration_sec=bad)


# --- Should-Fix 7: host paths in grok spec ---------------------------------------
def test_grok_spec_media_paths_are_portable(tmp_path):
    bp = {
        "control_mode": "pinned_keyframes",
        "image": "/workspace/secret/hero.png",
        "last_frame": str(tmp_path / "end.png"),
        "keyframes": [{"image": "/home/box/k.png", "timestamp_s": 1.0}],
        "reference_images": ["refs/rel.png", "C:\\host\\win.png"],
    }
    spec = GrokImagineProvider().compile_handoff_spec({"shot_id": "s1", "blueprint": bp})
    assert [i["path"] for i in spec["images"]] == [
        "hero.png", "end.png", "k.png", "refs/rel.png", "win.png",
    ]
    assert spec["image_path"] == "hero.png"
    assert spec["last_frame_path"] == "end.png"
    assert spec["keyframes"][0]["path"] == "k.png"
    text = json.dumps(spec)
    for leak in ("/workspace", "/home/box", str(tmp_path), "C:"):
        assert leak not in text
    r = GrokImagineProvider().execute({"shot_id": "s1", "blueprint": bp}, tmp_path / "out")
    written = json.loads((tmp_path / "out" / "handoff_spec.json").read_text())
    assert written == spec
    assert r["status"] == "awaiting_manual_handoff"


def test_grok_spec_relative_media_paths_unchanged():
    bp = {"control_mode": "pinned_keyframes", "image": "frames/hero_start.png",
          "last_frame": "frames/hero_end.png"}
    spec = GrokImagineProvider().compile_handoff_spec({"shot_id": "s1", "blueprint": bp})
    assert [i["path"] for i in spec["images"]] == ["frames/hero_start.png", "frames/hero_end.png"]


def test_grok_spec_rejects_relative_media_path_escaping_upward(tmp_path):
    bp = {"image": "../outside/hero.png"}
    r = GrokImagineProvider().execute({"shot_id": "s1", "blueprint": bp}, tmp_path / "out")
    assert r["status"] == "invalid_blueprint"


# --- Nit: symlinked manual_clip_path is not followed ----------------------------
@pytest.mark.parametrize("name", ALL_PROVIDERS)
def test_symlinked_manual_clip_is_not_ingested(name, tmp_path):
    real = tmp_path / "real.mp4"
    real.write_bytes(b"synthetic-clip")
    link = tmp_path / "link.mp4"
    link.symlink_to(real)
    cls, base = _ALL_PROVIDERS[name]
    out = tmp_path / "out"
    r = cls().execute(
        {"shot_id": "s1", "blueprint": {**base, "manual_clip_path": str(link)}}, out
    )
    assert r["passed"] is False
    assert r["status"] == "awaiting_manual_handoff", r
    if name == "grok_imagine":
        assert r["errors"] == ["manual_clip_path not found: link.mp4"]
    else:
        assert r["errors"] == ["manual_clip_path is a symlink (not followed): link.mp4"]
    assert not list(out.glob("*_skinned*"))


@pytest.mark.parametrize("name", _CLIP_PROVIDERS)
def test_ingest_clip_refuses_symlink(name, tmp_path):
    real = tmp_path / "real.mp4"
    real.write_bytes(b"synthetic-clip")
    link = tmp_path / "link.mp4"
    link.symlink_to(real)
    cls, _ = _ALL_PROVIDERS[name]
    r = cls().ingest_clip(link, tmp_path / "out", "s1")
    assert r["status"] == "manual_clip_missing" and r["passed"] is False
    assert not list((tmp_path / "out").glob("*_skinned*"))


# --- Nit: kling rejects non-positive duration_s -----------------------------------
@pytest.mark.parametrize("bad", [-3, -0.5, 0, 0.0])
def test_kling_rejects_non_positive_duration(bad, tmp_path):
    r = _manual_handoff("kling", tmp_path, duration_s=bad)
    assert r["status"] == "invalid_blueprint", r


# --- Should-Fix 8: host paths in JSON-RPC responses -------------------------------
def _rpc(method, params=None):
    from animepipe.adapter.json_rpc import handle_rpc_request

    req = {"jsonrpc": "2.0", "id": 1, "method": method}
    if params is not None:
        req["params"] = params
    return handle_rpc_request(req)


HOST_MARKERS = ("/workspace", "/home/box", "/tmp/", "../../")


@pytest.mark.parametrize(
    "missing",
    ["/workspace/a.json", "../../home/box/x.json", "/tmp/pytest-x/missing.json", "/workspace/runs/"],
)
def test_rpc_plan_batch_error_does_not_leak_host_paths(missing):
    resp = _rpc("plan_batch", {"contract_paths": [missing], "run_dir": "/workspace/runs/x"})
    assert resp["error"]["code"] == -32602
    msg = resp["error"]["message"]
    assert "plan_batch failed" in msg
    for marker in HOST_MARKERS:
        assert marker not in msg, msg


def test_rpc_validate_contract_errors_do_not_leak_host_paths(fixtures_contract=None):
    doc = {
        "shot_id": "s1",
        "route": "BlueprintRoute",
        "asset_pack": "/workspace/secret/pack",
    }
    resp = _rpc("validate_contract", {"contract": doc, "check_files": True})
    text = json.dumps(resp)
    for marker in ("/workspace", "/home/box", "/tmp/"):
        assert marker not in text, text


def test_rpc_sanitizer_unit():
    from animepipe.adapter.json_rpc import _sanitize_text

    assert _sanitize_text("not found: /workspace/a.json") == "not found: a.json"
    assert _sanitize_text("not found: ../../home/box/x.json") == "not found: x.json"
    assert _sanitize_text("missing: audio/shot1.wav") == "missing: audio/shot1.wav"
    assert _sanitize_text("<root>: 'route' is a required property") == "<root>: 'route' is a required property"
    assert _sanitize_text("ratio 16/9 and a/b") == "ratio 16/9 and a/b"


# --- Pass 2 Should-Fix 7: host paths in grok receipts ----------------------------
GROK_RECEIPT_HOST_MARKERS = ("/workspace", "/home/box", "/tmp/", "../")


def _assert_no_grok_receipt_host_paths(receipt, tmp_path):
    text = json.dumps(receipt)
    for marker in (*GROK_RECEIPT_HOST_MARKERS, str(tmp_path)):
        assert marker not in text, (marker, text)
    for key in ("handoff_spec_path",):
        if key in receipt:
            assert not Path(receipt[key]).is_absolute()
    assert all(not Path(p).is_absolute() for p in receipt["output_paths"])


def test_grok_receipt_awaiting_handoff_has_portable_paths(tmp_path):
    from animepipe.skinning.provider import to_stage_receipt

    out = tmp_path / "abs" / "await"
    assert out.is_absolute()
    bp = {"control_mode": "pinned_keyframes", "image": "/workspace/secret/hero.png",
          "last_frame": "frames/end.png"}
    r = GrokImagineProvider().execute({"shot_id": "s1", "blueprint": bp}, out)
    assert r["status"] == "awaiting_manual_handoff"
    assert r["handoff_spec_path"] == "handoff_spec.json"
    assert r["output_paths"] == ["handoff_spec.json"]
    assert (out / r["handoff_spec_path"]).is_file()
    _assert_no_grok_receipt_host_paths(r, tmp_path)
    _assert_no_grok_receipt_host_paths(to_stage_receipt(r), tmp_path)


def test_grok_receipt_ingested_manual_clip_has_portable_paths(tmp_path):
    from animepipe.skinning.provider import to_stage_receipt

    clip = tmp_path / "manual.mp4"
    clip.write_bytes(b"synthetic-clip")
    out = tmp_path / "abs" / "ingest"
    bp = {"control_mode": "image_to_video", "image": "frames/hero.png",
          "manual_clip_path": str(clip)}
    r = GrokImagineProvider().execute({"shot_id": "s1", "blueprint": bp}, out)
    assert r["passed"] is True and r["status"] == "ingested_manual_clip", r
    assert r["handoff_spec_path"] == "handoff_spec.json"
    assert r["output_paths"] == ["s1_skinned.mp4"]
    assert (out / r["output_paths"][0]).read_bytes() == clip.read_bytes()
    _assert_no_grok_receipt_host_paths(r, tmp_path)
    sr = to_stage_receipt(r)
    assert sr["output_paths"] == ["s1_skinned.mp4"]
    _assert_no_grok_receipt_host_paths(sr, tmp_path)


def test_grok_receipt_relative_output_dir_matches_kling_style(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    r = GrokImagineProvider().execute(
        {"shot_id": "s1", "blueprint": {"image": "hero.png"}}, Path("rel_out")
    )
    assert r["handoff_spec_path"] == "handoff_spec.json"
    assert r["output_paths"] == ["handoff_spec.json"]
